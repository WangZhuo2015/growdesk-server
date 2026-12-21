#!/usr/bin/env python3
"""Exercise only migration 27 against a disposable, harness-owned PostgreSQL."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("growdesk_owned_go_integration", ROOT / "scripts/go-integration.py")
if spec is None or spec.loader is None:
    raise RuntimeError("cannot load OwnedEnvironment")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
owned = module.OwnedEnvironment()


def run_migration(env: dict[str, str], expected: bool, scenario: str) -> None:
    result = subprocess.run(
        ["node", "scripts/mcp-oauth-migrate.mjs", "--apply"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if (result.returncode == 0) != expected:
        # Do not print environment or driver output: it can contain connection details.
        safe = (result.stderr or result.stdout).strip().splitlines()
        detail = safe[-1] if safe else "no diagnostic"
        raise AssertionError(f"{scenario}: unexpected result ({detail[:180]})")
    print(f"PASS {scenario}", flush=True)


def main() -> None:
    try:
        owned.start()
        url = owned.env["DATABASE_URL"]
        env = dict(owned.env, DATABASE_URL=url)
        migration = (ROOT / "prisma/migrations/202610200027_mcp_oauth/migration.sql").read_bytes()
        expected_checksum = hashlib.sha256(migration).hexdigest()

        # OwnedEnvironment applied all migrations 001..027. Reset only this
        # disposable DB's MCP tables, then emulate Prisma's existing journal.
        owned.sql("DROP TABLE public.mcp_oauth_authorization_codes, public.mcp_oauth_refresh_credentials, public.mcp_oauth_grants, public.mcp_oauth_clients CASCADE;")
        owned.sql("""
            CREATE TABLE public._prisma_migrations (
              id VARCHAR(36) PRIMARY KEY NOT NULL,
              checksum VARCHAR(64) NOT NULL,
              finished_at TIMESTAMPTZ(6),
              migration_name VARCHAR(255) NOT NULL,
              logs TEXT,
              rolled_back_at TIMESTAMPTZ(6),
              started_at TIMESTAMPTZ(6) NOT NULL DEFAULT CURRENT_TIMESTAMP,
              applied_steps_count INTEGER NOT NULL DEFAULT 0
            );
        """)

        run_migration(env, True, "first apply on empty MCP schema")
        run_migration(env, True, "repeat apply is journal-idempotent")
        count = owned.sql("SELECT count(*) FROM public._prisma_migrations WHERE migration_name='202610200027_mcp_oauth' AND finished_at IS NOT NULL AND rolled_back_at IS NULL;")
        assert count == "1", "repeat inserted duplicate successful migration rows"
        ledger = owned.sql("SELECT checksum || '|' || applied_steps_count FROM public._prisma_migrations WHERE migration_name='202610200027_mcp_oauth' AND finished_at IS NOT NULL AND rolled_back_at IS NULL;")
        assert ledger == f"{expected_checksum}|1", "Prisma journal checksum or migration step count is incorrect"

        owned.sql("UPDATE public._prisma_migrations SET checksum=repeat('0',64) WHERE migration_name='202610200027_mcp_oauth';")
        run_migration(env, False, "mismatched migration checksum is refused")
        owned.sql(f"UPDATE public._prisma_migrations SET checksum='{expected_checksum}' WHERE migration_name='202610200027_mcp_oauth';")

        owned.sql("DROP TABLE public.mcp_oauth_refresh_credentials;")
        run_migration(env, False, "matching journal with a missing MCP table is refused")

        # Cause a real SQL failure after the first two CREATE TABLE statements;
        # the migration transaction must leave neither partial tables nor journal.
        owned.sql("""
            DROP TABLE IF EXISTS public.mcp_oauth_authorization_codes, public.mcp_oauth_refresh_credentials,
              public.mcp_oauth_grants, public.mcp_oauth_clients CASCADE;
            DELETE FROM public._prisma_migrations WHERE migration_name='202610200027_mcp_oauth';
            CREATE TABLE public.test_mcp_migration_collision (id INTEGER PRIMARY KEY);
            CREATE INDEX ix_mcp_oauth_codes_user_expires ON public.test_mcp_migration_collision(id);
        """)
        run_migration(env, False, "induced DDL failure is rejected")
        remaining = owned.sql("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relname IN ('mcp_oauth_clients','mcp_oauth_authorization_codes','mcp_oauth_grants','mcp_oauth_refresh_credentials');")
        journal = owned.sql("SELECT count(*) FROM public._prisma_migrations WHERE migration_name='202610200027_mcp_oauth';")
        assert remaining == "0" and journal == "0", "DDL failure left partial MCP tables or a journal row"
        owned.sql("DROP TABLE public.test_mcp_migration_collision;")
        print("PASS DDL error rolled back all four tables and the Prisma journal entry", flush=True)

        owned.sql("CREATE TABLE public.mcp_oauth_clients (client_id TEXT PRIMARY KEY);")
        run_migration(env, False, "unledgered MCP relation is refused")
        remaining = owned.sql("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relname IN ('mcp_oauth_clients','mcp_oauth_authorization_codes','mcp_oauth_grants','mcp_oauth_refresh_credentials');")
        assert remaining == "1", "refusal unexpectedly changed the pre-existing relation"
        print("Owned PostgreSQL migration checks passed.", flush=True)
    finally:
        owned.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        detail = str(error).replace("\n", " ")[:240]
        print(f"Owned migration check failed ({type(error).__name__}: {detail}).", file=sys.stderr, flush=True)
        sys.exit(1)
