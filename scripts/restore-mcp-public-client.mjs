#!/usr/bin/env node

import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { resolve } from "node:path";
import { isIP } from "node:net";
import { Client } from "pg";

const SOURCE_FIELDS = [
  "client_id",
  "client_name",
  "redirect_uris",
  "scope",
  "token_endpoint_auth_method",
  "is_dynamic",
  "created_at",
];
const ALLOWED_SCOPES = new Set([
  "app:read",
  "app:write",
  "baby:read",
  "baby:write",
]);
const MAX_SOURCE_BYTES = 16 * 1024;

class CliError extends Error {}

function fail(message) {
  throw new CliError(message);
}

function parseArgs(argv) {
  const result = {};
  for (let i = 0; i < argv.length; i += 1) {
    const key = argv[i];
    if (["--source", "--client-id", "--environment", "--trusted-private-host"].includes(key)) {
      if (result[key] !== undefined || !argv[i + 1] || argv[i + 1].startsWith("--")) {
        fail(`Expected one value for ${key}`);
      }
      result[key] = argv[++i];
    } else {
      fail(`Unknown argument: ${key}`);
    }
  }
  if (!result["--source"] || !result["--client-id"] || !result["--environment"]) {
    fail("Usage: restore-mcp-public-client.mjs --source <public-json> --client-id <expected-id> --environment <test|production>");
  }
  if (!new Set(["test", "production"]).has(result["--environment"])) {
    fail("--environment must be test or production");
  }
  return {
    sourcePath: result["--source"],
    expectedClientId: result["--client-id"],
    environment: result["--environment"],
    trustedPrivateHost: result["--trusted-private-host"] || "",
  };
}

function validateTimestamp(value) {
  if (typeof value !== "string") fail("created_at must be an RFC3339 timestamp");
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,3}))?(Z|[+-]\d{2}:\d{2})$/.exec(value);
  if (!match) fail("created_at must be an RFC3339 timestamp with at most millisecond precision");
  const [, yearText, monthText, dayText, hourText, minuteText, secondText, , offset] = match;
  const year = Number(yearText);
  const month = Number(monthText);
  const day = Number(dayText);
  const hour = Number(hourText);
  const minute = Number(minuteText);
  const second = Number(secondText);
  const offsetMatch = /^([+-])(\d{2}):(\d{2})$/.exec(offset);
  const offsetHour = offsetMatch ? Number(offsetMatch[2]) : 0;
  const offsetMinute = offsetMatch ? Number(offsetMatch[3]) : 0;
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (
    year < 1 || month < 1 || month > 12 || day < 1 || day > days[month - 1] ||
    hour > 23 || minute > 59 || second > 59 || offsetHour > 23 || offsetMinute > 59
  ) {
    fail("created_at is not a valid calendar timestamp");
  }
  const milliseconds = Date.parse(value);
  if (!Number.isFinite(milliseconds)) fail("created_at is not a valid timestamp");
  if (milliseconds > Date.now()) fail("created_at cannot be in the future");
  return new Date(milliseconds).toISOString();
}

function normalizeSource(source, expectedClientId) {
  if (!source || typeof source !== "object" || Array.isArray(source)) {
    fail("Source JSON must contain one public client object");
  }
  const keys = Object.keys(source);
  const unknown = keys.filter((key) => !SOURCE_FIELDS.includes(key));
  const missing = SOURCE_FIELDS.filter((key) => !Object.hasOwn(source, key));
  if (unknown.length) fail(`Source contains unsupported fields: ${unknown.join(", ")}`);
  if (missing.length) fail(`Source is missing required fields: ${missing.join(", ")}`);

  if (typeof source.client_id !== "string" || !/^dcr_[a-f0-9]{32}$/.test(source.client_id)) {
    fail("client_id must be a legacy dcr_ UUID identifier");
  }
  if (source.client_id !== expectedClientId) fail("Source client_id does not match --client-id");
  if (typeof source.client_name !== "string") fail("client_name must be a string");
  const nameLength = Array.from(source.client_name).length;
  if (
    nameLength < 1 || nameLength > 200 || !source.client_name.trim() ||
    /[\r\n\0]/.test(source.client_name)
  ) {
    fail("client_name must contain 1 to 200 characters");
  }
  if (!Array.isArray(source.redirect_uris) || source.redirect_uris.length < 1 || source.redirect_uris.length > 20) {
    fail("redirect_uris must contain 1 to 20 HTTPS callback URIs");
  }
  const redirectUris = [];
  const seenRedirects = new Set();
  for (const uri of source.redirect_uris) {
    if (typeof uri !== "string" || !uri || uri.length > 2048 || /[\r\n\0*]/.test(uri) || uri.includes("#")) {
      fail("Every redirect_uri must be an exact HTTPS URI without wildcard or fragment");
    }
    let parsed;
    try {
      parsed = new URL(uri);
    } catch {
      fail("Every redirect_uri must be an absolute HTTPS URI");
    }
    if (parsed.protocol !== "https:" || !parsed.host || parsed.username || parsed.password) {
      fail("Every redirect_uri must be an absolute HTTPS URI without credentials");
    }
    if (seenRedirects.has(uri)) fail("redirect_uris must be unique");
    seenRedirects.add(uri);
    redirectUris.push(uri);
  }
  if (typeof source.scope !== "string" || source.scope.length > 512 || /[\r\n\0]/.test(source.scope)) {
    fail("scope must be a bounded space-separated string");
  }
  const requestedScopes = source.scope.trim().split(/\s+/).filter(Boolean);
  if (requestedScopes.length === 0 || requestedScopes.some((scope) => !ALLOWED_SCOPES.has(scope))) {
    fail("scope must contain only supported app and baby scopes");
  }
  const scopes = [...new Set(requestedScopes)].sort();
  if (scopes.length > ALLOWED_SCOPES.size) fail("scope exceeds the supported scope limit");
  if (source.token_endpoint_auth_method !== "none") {
    fail("Only public clients using token_endpoint_auth_method=none can be restored");
  }
  if (source.is_dynamic !== true) fail("Only a verified dynamic client can be restored");

  return {
    clientId: source.client_id,
    clientName: source.client_name,
    redirectUris,
    scopes,
    createdAt: validateTimestamp(source.created_at),
  };
}

function databaseTarget(databaseUrl, environment, trustedPrivateHost = "") {
  if (!databaseUrl) fail("DATABASE_URL must be explicitly set");
  let url;
  try {
    url = new URL(databaseUrl);
  } catch {
    fail("DATABASE_URL must be a PostgreSQL URL");
  }
  if (!["postgres:", "postgresql:"].includes(url.protocol)) fail("DATABASE_URL must be a PostgreSQL URL");
  let database;
  let role;
  let password;
  try {
    database = decodeURIComponent(url.pathname.slice(1));
    role = decodeURIComponent(url.username);
    password = decodeURIComponent(url.password);
  } catch {
    fail("DATABASE_URL contains invalid percent encoding");
  }
  const host = url.hostname;
  const port = Number(url.port || 5432);
  const queryKeys = [...new Set([...url.searchParams.keys()])];
  const sslModes = url.searchParams.getAll("sslmode");
  if (
    !host || !url.username || !url.password || !database ||
    !Number.isInteger(port) || port < 1 || port > 65535 ||
    queryKeys.some((key) => key !== "sslmode") || sslModes.length > 1 || url.hash
  ) {
    fail("DATABASE_URL must include host, port, database, role, and password");
  }
  const sslMode = sslModes[0] || "";
  const loopbackHost = host === "127.0.0.1" || host === "[::1]";
  if (trustedPrivateHost) {
    const octets = trustedPrivateHost.split(".").map(Number);
    const privateIPv4 = isIP(trustedPrivateHost) === 4 && (
      octets[0] === 10 || (octets[0] === 172 && octets[1] >= 16 && octets[1] <= 31) ||
      (octets[0] === 192 && octets[1] === 168)
    );
    if (environment !== "production" || !privateIPv4 || host !== trustedPrivateHost || !["", "disable"].includes(sslMode)) {
      fail("Trusted private host must be an exact, explicitly verified production private IPv4 target");
    }
  }
  if (environment === "test") {
    if (
      host !== "127.0.0.1" || port === 5432 ||
      !/^test_[a-z0-9_]+$/.test(database) || !/^test_[a-z0-9_]+$/.test(role) ||
      !["", "disable"].includes(sslMode)
    ) {
      fail("Test mode requires 127.0.0.1, a non-default port, and test_-prefixed database and role");
    }
  } else if (trustedPrivateHost) {
    // An operator must first verify this exact address belongs to the local
    // Docker PostgreSQL instance; this flag never applies to test mode.
  } else if (loopbackHost) {
    if (sslMode !== "disable") {
      fail("Production loopback mode requires an explicit DATABASE_URL sslmode=disable");
    }
  } else if (!["require", "verify-full"].includes(sslMode)) {
    fail("Production remote mode requires DATABASE_URL sslmode=require or sslmode=verify-full");
  }
  return {
    host: host.replace(/^\[|\]$/g, ""),
    port,
    database,
    role,
    password,
    ssl: environment === "test" || loopbackHost || trustedPrivateHost ? false : { rejectUnauthorized: true },
  };
}

function sameStrings(actual, expected) {
  return Array.isArray(actual) && actual.length === expected.length && actual.every((value, index) => value === expected[index]);
}

async function readSource(path) {
  const raw = await readFile(path);
  if (raw.byteLength === 0 || raw.byteLength > MAX_SOURCE_BYTES) fail("Source JSON must be between 1 byte and 16 KiB");
  try {
    return JSON.parse(raw.toString("utf8"));
  } catch {
    fail("Source file is not valid JSON");
  }
}

async function restoreClient(source, databaseUrl, environment, trustedPrivateHost = "") {
  const target = databaseTarget(databaseUrl, environment, trustedPrivateHost);
  const client = new Client({
    host: target.host,
    port: target.port,
    database: target.database,
    user: target.role,
    password: target.password,
    ssl: target.ssl,
    application_name: "mcp-public-client-restore",
    statement_timeout: 10000,
    query_timeout: 10000,
  });
  let inTransaction = false;
  try {
    await client.connect();
    const identity = await client.query(`
      SELECT current_database() AS database, current_user AS role, r.rolsuper AS is_superuser,
             pg_catalog.host(inet_server_addr()) AS address
      FROM pg_catalog.pg_roles r WHERE r.rolname = current_user
    `);
    const row = identity.rows[0];
    if (!row || row.database !== target.database || row.role !== target.role || row.is_superuser !== false) {
      fail("Connected PostgreSQL identity does not match the explicit non-superuser target");
    }
    if (trustedPrivateHost && row.address !== trustedPrivateHost) fail("Connected PostgreSQL address does not match the trusted private host");

    await client.query("BEGIN");
    inTransaction = true;
    await client.query("SET LOCAL lock_timeout = '5s'");
    await client.query("SET LOCAL statement_timeout = '10s'");
    await client.query("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", [source.clientId]);
    const existing = await client.query(`
      SELECT client_id, client_name, redirect_uris, token_endpoint_auth_method,
             client_secret_hash IS NULL AS is_public, scope
      FROM public.mcp_oauth_clients
      WHERE client_id = $1
      FOR UPDATE
    `, [source.clientId]);

    if (existing.rowCount > 0) {
      const current = existing.rows[0];
      const same = current.client_id === source.clientId &&
        current.client_name === source.clientName &&
        current.token_endpoint_auth_method === "none" &&
        current.is_public === true &&
        sameStrings(current.redirect_uris, source.redirectUris) &&
        sameStrings([...current.scope].sort(), source.scopes);
      if (!same) fail("Existing client row conflicts with the trusted public metadata; nothing was changed");
      await client.query("COMMIT");
      inTransaction = false;
      return "noop";
    }

    await client.query(`
      INSERT INTO public.mcp_oauth_clients
        (client_id, client_name, redirect_uris, token_endpoint_auth_method, client_secret_hash, scope, created_at)
      VALUES ($1, $2, $3::text[], 'none', NULL, $4::text[], $5::timestamptz)
    `, [source.clientId, source.clientName, source.redirectUris, source.scopes, source.createdAt]);
    await client.query("COMMIT");
    inTransaction = false;
    return "restored";
  } catch (error) {
    if (inTransaction) {
      try {
        await client.query("ROLLBACK");
      } catch {
        // Preserve the original failure while ensuring the connection is closed.
      }
    }
    if (error instanceof CliError) throw error;
    const code = typeof error?.code === "string" && /^[A-Z0-9]{5}$/.test(error.code) ? ` (SQLSTATE ${error.code})` : "";
    throw new Error(`PostgreSQL operation failed${code}`);
  } finally {
    try {
      await client.end();
    } catch {
      // Do not leak driver details or override the transaction result.
    }
  }
}

async function main(argv = process.argv.slice(2)) {
  const args = parseArgs(argv);
  const expectedClientId = args.expectedClientId;
  if (!/^dcr_[a-f0-9]{32}$/.test(expectedClientId)) fail("--client-id must be a legacy dcr_ UUID identifier");
  const source = normalizeSource(await readSource(args.sourcePath), expectedClientId);
  const result = await restoreClient(source, process.env.DATABASE_URL, args.environment, args.trustedPrivateHost);
  process.stdout.write(`${result} client_id=${source.clientId}\n`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main().catch((error) => {
    process.stderr.write(`restore failed: ${error instanceof Error ? error.message : "unknown error"}\n`);
    process.exitCode = 1;
  });
}

export { databaseTarget, normalizeSource, parseArgs, restoreClient };
