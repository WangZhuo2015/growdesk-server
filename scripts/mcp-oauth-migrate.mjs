import { createHash, randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import { fileURLToPath, pathToFileURL } from "node:url";
import path from "node:path";
import { Client } from "pg";
import { parse as parsePostgresUrl } from "pg-connection-string";

const MIGRATION_NAME = "202610200027_mcp_oauth";
const LOCK_NAMESPACE = 1196576599;
const LOCK_ID = 27;
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const MIGRATION_PATH = path.join(ROOT, "prisma", "migrations", MIGRATION_NAME, "migration.sql");
const MCP_TABLES = [
  "mcp_oauth_clients",
  "mcp_oauth_authorization_codes",
  "mcp_oauth_grants",
  "mcp_oauth_refresh_credentials",
];
const REQUIRED_JOURNAL_COLUMNS = [
  "id", "checksum", "finished_at", "migration_name", "logs", "rolled_back_at", "started_at", "applied_steps_count",
];
const EXPECTED_MCP_FKS = [
  { table: "mcp_oauth_authorization_codes", name: "mcp_oauth_authorization_codes_client_id_fkey", target: "mcp_oauth_clients", columns: ["client_id"], targetColumns: ["client_id"] },
  { table: "mcp_oauth_authorization_codes", name: "mcp_oauth_authorization_codes_user_id_fkey", target: "users", columns: ["user_id"], targetColumns: ["id"] },
  { table: "mcp_oauth_authorization_codes", name: "mcp_oauth_authorization_codes_session_id_fkey", target: "device_sessions", columns: ["session_id"], targetColumns: ["id"] },
  { table: "mcp_oauth_authorization_codes", name: "mcp_oauth_authorization_codes_family_id_fkey", target: "families", columns: ["family_id"], targetColumns: ["id"] },
  { table: "mcp_oauth_authorization_codes", name: "mcp_oauth_authorization_codes_family_id_baby_id_fkey", target: "babies", columns: ["family_id", "baby_id"], targetColumns: ["family_id", "id"] },
  { table: "mcp_oauth_grants", name: "mcp_oauth_grants_client_id_fkey", target: "mcp_oauth_clients", columns: ["client_id"], targetColumns: ["client_id"] },
  { table: "mcp_oauth_grants", name: "mcp_oauth_grants_user_id_fkey", target: "users", columns: ["user_id"], targetColumns: ["id"] },
  { table: "mcp_oauth_grants", name: "mcp_oauth_grants_session_id_fkey", target: "device_sessions", columns: ["session_id"], targetColumns: ["id"] },
  { table: "mcp_oauth_grants", name: "mcp_oauth_grants_family_id_fkey", target: "families", columns: ["family_id"], targetColumns: ["id"] },
  { table: "mcp_oauth_grants", name: "mcp_oauth_grants_family_id_baby_id_fkey", target: "babies", columns: ["family_id", "baby_id"], targetColumns: ["family_id", "id"] },
  { table: "mcp_oauth_refresh_credentials", name: "mcp_oauth_refresh_credentials_grant_id_fkey", target: "mcp_oauth_grants", columns: ["grant_id"], targetColumns: ["id"] },
  { table: "mcp_oauth_refresh_credentials", name: "mcp_oauth_refresh_credentials_client_id_fkey", target: "mcp_oauth_clients", columns: ["client_id"], targetColumns: ["client_id"] },
];

export function checksumMigration(sql) {
  return createHash("sha256").update(sql).digest("hex");
}

export async function readMcpOAuthMigration() {
  const bytes = await readFile(MIGRATION_PATH);
  return { sql: bytes.toString("utf8"), checksum: createHash("sha256").update(bytes).digest("hex") };
}

async function assertJournalAndSchema(client) {
  const trusted = await client.query(`
    SELECT n.nspname,
           pg_get_userbyid(n.nspowner) AS schema_owner,
           c.relkind,
           pg_get_userbyid(c.relowner) AS journal_owner,
           current_user AS current_user,
           has_schema_privilege(current_user, n.oid, 'USAGE') AS can_use,
           has_schema_privilege(current_user, n.oid, 'CREATE') AS can_create,
           EXISTS (
             SELECT 1 FROM aclexplode(COALESCE(n.nspacl, acldefault('n', n.nspowner))) acl
             WHERE acl.privilege_type = 'CREATE'
               AND acl.grantee NOT IN (
                 n.nspowner,
                 COALESCE((SELECT oid FROM pg_roles WHERE rolname = 'pg_database_owner'), n.nspowner)
               )
           ) AS untrusted_create_grant
    FROM pg_namespace n
    LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = '_prisma_migrations'
    WHERE n.nspname = 'public'
  `);
  const row = trusted.rows[0];
  if (!row || !row.relkind) throw new Error("public._prisma_migrations is required");
  if (row.relkind !== "r") throw new Error("public._prisma_migrations must be a regular table");
  if (row.journal_owner !== row.current_user) throw new Error("Prisma journal owner must match the migration role");
  if (![row.current_user, "pg_database_owner"].includes(row.schema_owner)) {
    throw new Error("public schema owner is not trusted");
  }
  if (!row.can_use || !row.can_create || row.untrusted_create_grant) {
    throw new Error("public schema privileges are not trusted for migrations");
  }

  const columns = await client.query(`
    SELECT column_name FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = '_prisma_migrations'
  `);
  const actual = new Set(columns.rows.map(({ column_name }) => column_name));
  const missing = REQUIRED_JOURNAL_COLUMNS.filter((column) => !actual.has(column));
  if (missing.length) throw new Error("public._prisma_migrations has an incompatible schema");
}

async function assertBaseTablesAndKeys(client) {
  const result = await client.query(`
    SELECT c.relname, c.relkind
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public'
      AND c.relname = ANY($1::text[])
  `, [["users", "families", "device_sessions", "babies"]]);
  const tables = new Map(result.rows.map((row) => [row.relname, row.relkind]));
  for (const name of ["users", "families", "device_sessions", "babies"]) {
    if (!["r", "p"].includes(tables.get(name))) throw new Error(`Required public.${name} table is missing`);
  }

  const constraints = await client.query(`
    SELECT c.relname,
           k.contype,
           ARRAY(
             SELECT a.attname::text
             FROM unnest(k.conkey) WITH ORDINALITY key(attnum, ord)
             JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = key.attnum
             ORDER BY key.ord
           )::text[] AS columns
    FROM pg_constraint k
    JOIN pg_class c ON c.oid = k.conrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relname = ANY($1::text[])
      AND k.contype IN ('p', 'u')
  `, [["users", "families", "device_sessions", "babies"]]);
  const uniqueIndexes = await client.query(`
    SELECT c.relname,
           ARRAY(
             SELECT a.attname::text
             FROM unnest(i.indkey) WITH ORDINALITY key(attnum, ord)
             JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = key.attnum
             WHERE key.ord <= i.indnkeyatts
             ORDER BY key.ord
           )::text[] AS columns
    FROM pg_index i
    JOIN pg_class c ON c.oid = i.indrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relname = ANY($1::text[])
      AND i.indisunique AND i.indisvalid AND i.indpred IS NULL
  `, [["users", "families", "device_sessions", "babies"]]);
  const hasUnique = (table, columnNames) => constraints.rows.some((constraint) =>
    constraint.relname === table && ["p", "u"].includes(constraint.contype)
    && JSON.stringify(constraint.columns) === JSON.stringify(columnNames))
    || uniqueIndexes.rows.some((index) => index.relname === table
      && JSON.stringify(index.columns) === JSON.stringify(columnNames));
  for (const [table, keys] of [
    ["users", ["id"]],
    ["families", ["id"]],
    ["device_sessions", ["id"]],
    ["babies", ["family_id", "id"]],
  ]) {
    if (!hasUnique(table, keys)) {
      const found = constraints.rows.filter((constraint) => constraint.relname === table);
      throw new Error(`Required public.${table} key is missing (${JSON.stringify(found)})`);
    }
  }
}

async function mcpTableState(client) {
  const result = await client.query(`
    SELECT c.relname, c.relkind
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relname = ANY($1::text[])
  `, [MCP_TABLES]);
  const relations = new Map(result.rows.map(({ relname, relkind }) => [relname, relkind]));
  const present = MCP_TABLES.filter((name) => relations.has(name));
  if (present.some((name) => relations.get(name) !== "r")) {
    throw new Error("Existing MCP OAuth relations are not regular tables");
  }
  return { present, absent: MCP_TABLES.filter((name) => !relations.has(name)) };
}

async function assertMcpForeignKeys(client) {
  const result = await client.query(`
    SELECT c.relname AS table_name, k.conname, k.convalidated, target.relname AS target_table,
           ARRAY(
             SELECT a.attname::text FROM unnest(k.conkey) WITH ORDINALITY key(attnum, ord)
             JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = key.attnum
             ORDER BY key.ord
           )::text[] AS columns,
           ARRAY(
             SELECT a.attname::text FROM unnest(k.confkey) WITH ORDINALITY key(attnum, ord)
             JOIN pg_attribute a ON a.attrelid = target.oid AND a.attnum = key.attnum
             ORDER BY key.ord
           )::text[] AS target_columns
    FROM pg_constraint k
    JOIN pg_class c ON c.oid = k.conrelid
    JOIN pg_class target ON target.oid = k.confrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND k.contype = 'f'
      AND c.relname = ANY($1::text[])
  `, [MCP_TABLES]);
  const constraints = new Map(result.rows.map((row) => [`${row.table_name}:${row.conname}`, row]));
  for (const expected of EXPECTED_MCP_FKS) {
    const actual = constraints.get(`${expected.table}:${expected.name}`);
    if (!actual || actual.convalidated !== true || actual.target_table !== expected.target
      || JSON.stringify(actual.columns) !== JSON.stringify(expected.columns)
      || JSON.stringify(actual.target_columns) !== JSON.stringify(expected.targetColumns)) {
      throw new Error(`Required MCP OAuth foreign key is missing or invalid: ${expected.name}`);
    }
  }
}

async function migrationRows(client) {
  const result = await client.query(`
    SELECT checksum, finished_at, rolled_back_at
    FROM public._prisma_migrations
    WHERE migration_name = $1
    ORDER BY started_at, id
  `, [MIGRATION_NAME]);
  return result.rows;
}

/** Apply only migration 27. The caller owns the PG client and its explicit database URL. */
export async function applyMcpOAuthMigration(client) {
  if (!client || typeof client.query !== "function") throw new TypeError("A connected PostgreSQL client is required");
  const { sql, checksum } = await readMcpOAuthMigration();
  await client.query("BEGIN");
  try {
    await client.query("SET LOCAL lock_timeout = '5s'");
    await client.query("SET LOCAL statement_timeout = '30s'");
    // Pin every unqualified migration identifier to trusted schemas and serialize
    // this one named migration without blocking the rest of Prisma's history.
    await client.query("SET LOCAL search_path TO public, pg_catalog, pg_temp");
    await client.query("SELECT pg_advisory_xact_lock($1, $2)", [LOCK_NAMESPACE, LOCK_ID]);
    await assertJournalAndSchema(client);
    await assertBaseTablesAndKeys(client);

    const { present, absent } = await mcpTableState(client);
    const rows = await migrationRows(client);
    if (rows.some((row) => row.checksum !== checksum)) {
      throw new Error("Prisma journal checksum does not match migration 27");
    }
    const successful = rows.filter((row) => row.finished_at !== null && row.rolled_back_at === null);
    const unresolved = rows.some((row) => row.finished_at === null && row.rolled_back_at === null);

    if (successful.length) {
      if (successful.length !== 1 || unresolved || absent.length) {
        throw new Error("Prisma journal and MCP OAuth tables are inconsistent");
      }
      await assertMcpForeignKeys(client);
      await client.query("COMMIT");
      return { applied: false, skipped: true, migration: MIGRATION_NAME, checksum };
    }
    if (rows.length) throw new Error("Migration 27 has an unresolved Prisma journal entry");
    if (present.length) throw new Error("MCP OAuth tables exist without a matching Prisma journal entry");

    const startedAt = new Date();
    await client.query(sql);
    const after = await mcpTableState(client);
    if (after.absent.length) throw new Error("Migration 27 did not create all MCP OAuth tables");
    await assertMcpForeignKeys(client);
    await client.query(`
      INSERT INTO public._prisma_migrations
        (id, checksum, finished_at, migration_name, logs, started_at, applied_steps_count)
      VALUES ($1, $2, clock_timestamp(), $3, NULL, $4, $5)
    `, [randomUUID(), checksum, MIGRATION_NAME, startedAt, 1]);
    await client.query("COMMIT");
    return { applied: true, skipped: false, migration: MIGRATION_NAME, checksum };
  } catch (error) {
    try { await client.query("ROLLBACK"); } catch { /* preserve the original failure */ }
    throw error;
  }
}

function postgresClientConfig(value) {
  let url;
  try { url = new URL(value); } catch { throw new Error("DATABASE_URL must be an explicit PostgreSQL URL"); }
  if (!["postgres:", "postgresql:"].includes(url.protocol)
    || !url.hostname || !url.username || !url.pathname || url.pathname === "/") {
    throw new Error("DATABASE_URL must identify a PostgreSQL host, role, and database");
  }
  const parsed = parsePostgresUrl(value);
  if (!parsed.password) throw new Error("DATABASE_URL must include explicit PostgreSQL credentials");
  return {
    host: parsed.host,
    port: parsed.port ? Number(parsed.port) : 5432,
    user: parsed.user,
    password: parsed.password,
    database: parsed.database,
    ssl: parsed.ssl ?? false,
    sslnegotiation: parsed.sslnegotiation ?? "postgres",
    client_encoding: parsed.client_encoding || "UTF8",
    application_name: "growdesk-mcp-oauth-migration",
    fallback_application_name: "growdesk-mcp-oauth-migration",
    options: "-c timezone=UTC",
    replication: "false",
    binary: false,
    connectionTimeoutMillis: 10000,
    statement_timeout: 0,
    lock_timeout: 0,
    idle_in_transaction_session_timeout: 0,
    query_timeout: 35000,
  };
}

async function main(args) {
  if (args.length === 1 && args[0] === "--check") {
    const { sql, checksum } = await readMcpOAuthMigration();
    console.log(`${MIGRATION_NAME}: SQL readable, SHA-256 ${checksum}, ${sql.split(";").filter((part) => part.trim()).length} statements; no database connected.`);
    return;
  }
  if (args.length !== 1 || args[0] !== "--apply") {
    throw new Error("Choose exactly one explicit mode: --check or --apply");
  }
  const databaseUrl = process.env.DATABASE_URL;
  if (!databaseUrl) throw new Error("DATABASE_URL is required for --apply");
  const client = new Client(postgresClientConfig(databaseUrl));
  try {
    await client.connect();
    const result = await applyMcpOAuthMigration(client);
    console.log(`${result.applied ? "Applied" : "Already applied"} ${result.migration} (SHA-256 ${result.checksum}).`);
  } finally {
    await client.end();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  main(process.argv.slice(2)).catch((error) => {
    const code = typeof error?.code === "string" ? ` (${error.code})` : "";
    const message = error instanceof Error ? error.message : "unknown error";
    const safeMessage = message
      .replace(/postgres(?:ql)?:\/\/[^\s"'`]+/gi, "[redacted PostgreSQL URL]")
      .replace(/(password\s*[:=]\s*)\S+/gi, "$1[redacted]");
    console.error(`MCP OAuth migration failed${code}: ${safeMessage}`);
    process.exitCode = 1;
  });
}

export const mcpOAuthMigrationInfo = Object.freeze({
  name: MIGRATION_NAME,
  path: MIGRATION_PATH,
  tables: MCP_TABLES,
});
