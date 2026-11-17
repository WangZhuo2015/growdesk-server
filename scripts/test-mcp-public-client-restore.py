#!/usr/bin/env python3
"""Focused restore-cli checks on exclusively owned PostgreSQL/Redis."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import secrets
import signal
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]


def load_script(name: str, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, ROOT / "scripts" / name)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


OWNED = load_script("go-integration.py", "owned_restore_runtime")
OAUTH = load_script("go-mcp-oauth-integration.py", "owned_oauth_helpers")

CLIENT_GET = "/api/v1/mcp/oauth/clients/{}"
SCOPES = "app:read app:write baby:read baby:write"
REDIRECT = "https://client.invalid.test/callback"
RESTORE_CLI = ROOT / "scripts/restore-mcp-public-client.mjs"


def require_status(status, data, expected, label):
    if status != expected:
        error = data.get("error") if isinstance(data, dict) else None
        code = error.get("code") if isinstance(error, dict) else error
        raise AssertionError(f"{label}: expected HTTP {expected}, got {status}; {code}")
    return data


def run_restore(source_path: Path, client_id: str, env: dict[str, str]):
    return subprocess.run(
        ["node", str(RESTORE_CLI), "--source", str(source_path), "--client-id", client_id, "--environment", "test"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def fixture(client_id: str, **overrides):
    created_at = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="milliseconds")
    value = {
        "client_id": client_id,
        "client_name": "test_legacy_chatgpt_client",
        "redirect_uris": [REDIRECT],
        "scope": SCOPES,
        "token_endpoint_auth_method": "none",
        "is_dynamic": True,
        "created_at": created_at,
    }
    value.update(overrides)
    return value


def write_json(path: Path, value):
    path.write_text(json.dumps(value, separators=(",", ":")) + "\n")


def assert_rejected(source_path, client_id, env, label):
    result = run_restore(source_path, client_id, env)
    if result.returncode == 0:
        raise AssertionError(f"{label}: unsafe source unexpectedly accepted")
    if (
        "postgresql://" in result.stdout + result.stderr or
        "password" in result.stdout.lower() + result.stderr.lower() or
        "test_never_use_this" in result.stdout + result.stderr
    ):
        raise AssertionError(f"{label}: output exposed connection details")


def check_database_target_guards():
    module_url = json.dumps(RESTORE_CLI.as_uri())
    source = f"""
      import {{ databaseTarget }} from {module_url};
      const assert = (condition, label) => {{ if (!condition) throw new Error(label); }};
      const rejected = (url, environment) => {{
        try {{ databaseTarget(url, environment); return false; }} catch {{ return true; }}
      }};
      const test = databaseTarget('postgresql://test_role:test_password@127.0.0.1:55432/test_db?sslmode=disable', 'test');
      assert(test.ssl === false, 'owned test loopback URL');
      const prod4 = databaseTarget('postgresql://prod_role:test_password@127.0.0.1:5432/prod_db?sslmode=disable', 'production');
      assert(prod4.ssl === false, 'explicit IPv4 production loopback URL');
      const prodDefault = databaseTarget('postgresql://prod_role:test_password@127.0.0.1/prod_db?sslmode=disable', 'production');
      assert(prodDefault.port === 5432, 'production default PostgreSQL port');
      const prod6 = databaseTarget('postgresql://prod_role:test_password@[::1]:5432/prod_db?sslmode=disable', 'production');
      assert(prod6.ssl === false, 'explicit IPv6 production loopback URL');
      const remote = databaseTarget('postgresql://prod_role:test_password@db.example:5432/prod_db?sslmode=verify-full', 'production');
      assert(remote.ssl.rejectUnauthorized === true, 'remote production TLS verification');
      assert(rejected('postgresql://prod_role:test_password@db.example:5432/prod_db?sslmode=disable', 'production'), 'remote cleartext rejected');
      assert(rejected('postgresql://prod_role:test_password@127.0.0.1:5432/prod_db?sslmode=verify-full', 'production'), 'loopback TLS mode rejected');
      assert(rejected('postgresql://test_role:test_password@db.example:55432/test_db?sslmode=disable', 'test'), 'non-loopback test target rejected');
      assert(rejected('postgresql://test_role:test_password@127.0.0.1:55432/test_db?sslmode=disable&host=db.example', 'test'), 'connection-string query override rejected');
      process.stdout.write('PASS explicit PostgreSQL target guards\\n');
    """
    result = subprocess.run(
        ["node", "--input-type=module", "-e", source],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0 or result.stdout.strip() != "PASS explicit PostgreSQL target guards":
        raise AssertionError("PostgreSQL target guard checks failed")


def run(owned, binary):
    check_database_target_guards()
    owned.env["PUBLIC_BASE_URL"] = OAUTH.PUBLIC_URL
    base = owned.serve(binary)
    owner_suffix = owned.owner
    username = "test_restore_mcp_" + owner_suffix
    password = "test_password_" + secrets.token_hex(12)
    registered = require_status(*OWNED.http(base, "POST", "/api/v1/auth/register", {
        "username": username,
        "password": password,
        "displayName": "test_restore_mcp_user",
        "deviceLabel": "test_restore_mcp",
    }), 201, "create isolated OAuth owner")["data"]
    owner_token = registered["accessToken"]
    families = require_status(*OWNED.http(base, "GET", "/api/v1/families", token=owner_token), 200, "list isolated families")["data"]
    family_id = families[0]["id"]
    baby = require_status(*OWNED.http(base, "POST", f"/api/v1/families/{family_id}/babies", {
        "name": "test_restore_mcp_baby_" + owner_suffix,
        "birthDate": "2026-01-01",
        "gender": "girl",
    }, token=owner_token), 201, "create isolated test baby")["data"]

    client_id = "dcr_" + secrets.token_hex(16)
    with tempfile.TemporaryDirectory(prefix="test-mcp-client-restore-") as temp_dir:
        temp = Path(temp_dir)
        source_path = temp / "trusted-public-fixture.json"
        absent_status, absent_body = OWNED.http(base, "GET", CLIENT_GET.format(client_id))
        require_status(absent_status, absent_body, 404, "client lookup before restore")

        # Reject untrusted or broadened metadata before touching PostgreSQL.
        malformed = [
            (fixture(client_id, redirect_uris=["http://chatgpt.com/callback"]), "non-HTTPS redirect"),
            (fixture(client_id, scope="baby:read admin:write"), "unsupported scope"),
            (fixture(client_id, token_endpoint_auth_method="client_secret_post"), "confidential method"),
            ({**fixture(client_id), "client_secret": "test_never_use_this"}, "secret-bearing export"),
            (fixture(client_id, is_dynamic=False), "non-dynamic client"),
        ]
        for index, (value, label) in enumerate(malformed):
            path = temp / f"malformed-{index}.json"
            write_json(path, value)
            assert_rejected(path, client_id, owned.env, label)
        assert owned.sql(f"SELECT count(*) FROM public.mcp_oauth_clients WHERE client_id='{client_id}';") == "0"

        write_json(source_path, fixture(client_id))
        # Competing operators are serialized by the per-client transaction
        # lock: exactly one insert and one idempotent no-op.
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: run_restore(source_path, client_id, owned.env), range(2)))
        if any(result.returncode != 0 for result in results):
            raise AssertionError("concurrent restore failed")
        stdout = [result.stdout.strip() for result in results]
        if sorted(value.split(" ", 1)[0] for value in stdout) != ["noop", "restored"]:
            raise AssertionError("concurrent restore did not produce exactly one insert and one no-op")
        if any(value != f"{value.split(' ', 1)[0]} client_id={client_id}" for value in stdout):
            raise AssertionError("restore CLI emitted unexpected output")

        metadata_status, metadata_body = OWNED.http(base, "GET", CLIENT_GET.format(client_id))
        metadata = require_status(metadata_status, metadata_body, 200, "client lookup after restore")["data"]
        if (
            metadata.get("client_id") != client_id or
            metadata.get("client_name") != "test_legacy_chatgpt_client" or
            metadata.get("redirect_uris") != [REDIRECT] or
            metadata.get("scope") != " ".join(sorted(SCOPES.split())) or
            metadata.get("token_endpoint_auth_method") != "none" or
            "client_secret" in metadata or "client_secret_hash" in metadata
        ):
            raise AssertionError("restored public metadata did not match the trusted fixture")
        row = owned.sql(
            "SELECT client_id || '|' || client_name || '|' || token_endpoint_auth_method || '|' || "
            "(client_secret_hash IS NULL)::text || '|' || array_to_string(redirect_uris, ',') || '|' || "
            "array_to_string(scope, ',') FROM public.mcp_oauth_clients WHERE client_id='" + client_id + "';"
        )
        expected_row = "|".join([
            client_id,
            "test_legacy_chatgpt_client",
            "none",
            "true",
            REDIRECT,
            ",".join(sorted(SCOPES.split())),
        ])
        if row != expected_row:
            raise AssertionError("database row differs from exact public fixture metadata")
        if owned.sql(f"SELECT count(*) FROM public.mcp_oauth_clients WHERE client_id='{client_id}';") != "1":
            raise AssertionError("restore created duplicate client rows")
        expected_row = "|".join([
            client_id,
            "test_legacy_chatgpt_client",
            "none",
            "true",
            REDIRECT,
            ",".join(sorted(SCOPES.split())),
        ])

        # Valid metadata that differs from the restored row must fail closed,
        # with the row unchanged. A callback or scope must never be adopted.
        for index, (changes, label) in enumerate([
            ({"redirect_uris": ["https://chatgpt.com/connector/oauth/other"]}, "callback conflict"),
            ({"scope": "baby:read"}, "scope conflict"),
            ({"client_name": "test_different_name"}, "name conflict"),
        ]):
            conflict_path = temp / f"conflict-{index}.json"
            write_json(conflict_path, fixture(client_id, **changes))
            result = run_restore(conflict_path, client_id, owned.env)
            if result.returncode == 0 or "conflicts" not in result.stderr:
                raise AssertionError(f"{label}: conflicting metadata was not rejected")
            if owned.sql(f"SELECT count(*) FROM public.mcp_oauth_clients WHERE client_id='{client_id}';") != "1":
                raise AssertionError(f"{label}: conflicting metadata changed row count")
            current_row = owned.sql(
                "SELECT client_id || '|' || client_name || '|' || token_endpoint_auth_method || '|' || "
                "(client_secret_hash IS NULL)::text || '|' || array_to_string(redirect_uris, ',') || '|' || "
                "array_to_string(scope, ',') FROM public.mcp_oauth_clients WHERE client_id='" + client_id + "';"
            )
            if current_row != expected_row:
                raise AssertionError(f"{label}: conflict overwrote existing metadata")

        # Exercise the recovered ID through the real Go OAuth authorization
        # and S256 token exchange path in the owned environment.
        code, verifier, _ = OAUTH.authorize(base, owner_token, client_id, REDIRECT, baby["id"], scope=SCOPES)
        grant, headers = OAUTH.client_auth("none", client_id)
        status, tokens = OAUTH.exchange(base, grant, code, REDIRECT, verifier, headers=headers)
        require_status(status, tokens, 200, "S256 authorization-code exchange for restored public client")
        OAUTH.mcp(base, tokens["access_token"])

        # Exercise the operator's exact Docker address branch on this owned
        # container. PostgreSQL inet::text includes /32; host(inet) must compare
        # the actual address while retaining the db/role/ownership checks.
        private_host = owned.run(['docker', 'inspect', '--format', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', owned.pg])
        private_id = 'dcr_' + secrets.token_hex(16)
        private_source = temp / 'private-target.json'
        write_json(private_source, fixture(private_id))
        private_env = {**owned.env, 'DATABASE_URL': f'postgresql://{owned.role}:{owned.password}@{private_host}:5432/{owned.database}?sslmode=disable'}
        result = subprocess.run(['node', str(RESTORE_CLI), '--source', str(private_source), '--client-id', private_id, '--environment', 'production', '--trusted-private-host', private_host], cwd=ROOT, env=private_env, capture_output=True, text=True)
        assert result.returncode == 0 and result.stdout.strip() == f'restored client_id={private_id}', 'Owned Docker address recovery failed'
        assert owned.sql(f"SELECT count(*) FROM public.mcp_oauth_clients WHERE client_id='{private_id}'") == '1'

    return [
        "missing-client lookup returned 404 before restore",
        "invalid redirect, scope, confidential method, secret-bearing export, and non-dynamic client rejected",
        "explicit test, production-loopback, remote-TLS, and connection-string override guards passed",
        "two concurrent restores produced one INSERT and one no-op",
        "same client ID and exact public metadata persisted with NULL secret hash",
        "callback, scope, and name conflicts failed without overwriting the row",
        "restored client completed S256 authorization-code exchange and MCP audience validation",
        "explicit Docker private-host branch verifies actual server address and inserts into owned test database",
    ]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        raise RuntimeError("Refusing to overwrite an existing report")
    if not args.binary.is_file():
        raise RuntimeError("Go API binary must already exist")
    owned = OWNED.OwnedEnvironment()
    signal.signal(signal.SIGTERM, lambda signum, frame: (_ for _ in ()).throw(KeyboardInterrupt(f"signal {signum}")))
    try:
        owned.start()
        scenarios = run(owned, args.binary.resolve())
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps({
            "status": "PASS",
            "scenarios": scenarios,
            "owner": owned.owner,
            "environment": "owned-postgresql-18-redis-8",
        }, indent=2) + "\n")
        print(f"PASS {len(scenarios)} owned public-client recovery scenarios", flush=True)
    except Exception as error:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps({
            "status": "FAIL",
            "owner": owned.owner,
            "error": str(error),
        }, indent=2) + "\n")
        raise
    finally:
        owned.close()


if __name__ == "__main__":
    main()
