from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys

ROOT = Path('/home/ubuntu/Github/growdesk-server')
WRAPPER = Path('/tmp/mcp-oauth-admin-migrate.sql')
spec = importlib.util.spec_from_file_location('growdesk_owned_go_integration', ROOT / 'scripts/go-integration.py')
if spec is None or spec.loader is None:
    raise RuntimeError('cannot load owned PostgreSQL harness')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
owned = module.OwnedEnvironment()


def admin_psql(sql: str, *, expected_success: bool = True, target_db: str | None = None, app_role: str | None = None) -> str:
    args = [
        'docker', 'exec', '-u', 'postgres', '-i', owned.pg,
        'psql', '-X', '-At', '-v', 'ON_ERROR_STOP=1',
        '-v', 'target_db=' + (target_db or owned.database),
        '-v', 'app_role=' + (app_role or owned.role),
        '-U', 'postgres', '-d', owned.database, '-f', '-',
    ]
    result = subprocess.run(args, input=sql, text=True, env=owned.env, capture_output=True, check=False)
    if (result.returncode == 0) != expected_success:
        detail = (result.stderr or result.stdout).strip()
        raise AssertionError(f'psql expected_success={expected_success}: {detail[:1600] or "no diagnostic"}')
    return result.stdout + result.stderr


def run_wrapper(*, expected_success: bool, target_db: str | None = None, app_role: str | None = None) -> None:
    admin_psql(WRAPPER.read_text(), expected_success=expected_success, target_db=target_db, app_role=app_role)


def main() -> None:
    try:
        owned.start()
        # The owned harness has applied every SQL migration through 027. Reset
        # only MCP state and create a Prisma-shaped journal owned by postgres.
        admin_psql('''
          DROP TABLE public.mcp_oauth_authorization_codes, public.mcp_oauth_refresh_credentials,
            public.mcp_oauth_grants, public.mcp_oauth_clients CASCADE;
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
        ''')
        admin_psql('GRANT CREATE ON SCHEMA public TO :"app_role";')
        schema_acl_before = admin_psql("SELECT COALESCE(nspacl::text, 'NULL') FROM pg_namespace WHERE nspname='public';").strip().splitlines()[-1]

        run_wrapper(expected_success=True)
        print('PASS admin first apply against empty MCP schema', flush=True)
        schema_acl_after_first = admin_psql("SELECT COALESCE(nspacl::text, 'NULL') FROM pg_namespace WHERE nspname='public';").strip().splitlines()[-1]
        assert schema_acl_after_first == schema_acl_before, 'wrapper changed public schema ACL during first apply'
        owned.sql("INSERT INTO public.mcp_oauth_clients(client_id, client_name, redirect_uris) VALUES ('test_mcp_admin_wrapper_client', 'test client', ARRAY['https://example.test/callback']); DELETE FROM public.mcp_oauth_clients WHERE client_id='test_mcp_admin_wrapper_client';")
        print('PASS owned non-superuser runtime role can insert and delete MCP client', flush=True)
        run_wrapper(expected_success=True)
        print('PASS admin repeat skips exact applied migration', flush=True)
        schema_acl_after_repeat = admin_psql("SELECT COALESCE(nspacl::text, 'NULL') FROM pg_namespace WHERE nspname='public';").strip().splitlines()[-1]
        assert schema_acl_after_repeat == schema_acl_before, 'wrapper changed public schema ACL during repeat'
        print('PASS only MCP table DML grants are added; public schema ACL remains unchanged', flush=True)
        owned.sql("INSERT INTO public.mcp_oauth_clients(client_id, client_name, redirect_uris) VALUES ('test_mcp_admin_wrapper_client', 'test client', ARRAY['https://example.test/callback']); DELETE FROM public.mcp_oauth_clients WHERE client_id='test_mcp_admin_wrapper_client';")
        print('PASS runtime role retains MCP DML access after repeat', flush=True)
        row = admin_psql("SELECT checksum || '|' || applied_steps_count || '|' || count(*) OVER () FROM public._prisma_migrations WHERE migration_name='202610200027_mcp_oauth' AND finished_at IS NOT NULL AND rolled_back_at IS NULL;")
        assert 'a041112a8078635050e70d0b61ac1b0d0d300b23589f8dabca1e398b88516af9|1|1' in row
        print('PASS exact SHA-256 and single Prisma step are recorded once', flush=True)

        run_wrapper(expected_success=False, target_db='test_mcp_wrong_target')
        print('PASS mismatched explicit target database is rejected', flush=True)
        run_wrapper(expected_success=False, app_role='postgres')
        print('PASS superuser app_role is rejected', flush=True)

        admin_psql("UPDATE public._prisma_migrations SET checksum=repeat('0',64) WHERE migration_name='202610200027_mcp_oauth';")
        run_wrapper(expected_success=False)
        admin_psql("UPDATE public._prisma_migrations SET checksum='a041112a8078635050e70d0b61ac1b0d0d300b23589f8dabca1e398b88516af9' WHERE migration_name='202610200027_mcp_oauth';")
        print('PASS mismatched Prisma checksum is rejected', flush=True)

        admin_psql('DROP TABLE public.mcp_oauth_refresh_credentials;')
        run_wrapper(expected_success=False)
        print('PASS matching journal with missing MCP table is rejected', flush=True)

        admin_psql('''
          DROP TABLE IF EXISTS public.mcp_oauth_authorization_codes, public.mcp_oauth_refresh_credentials,
            public.mcp_oauth_grants, public.mcp_oauth_clients CASCADE;
          DELETE FROM public._prisma_migrations WHERE migration_name='202610200027_mcp_oauth';
          CREATE TABLE public.test_mcp_migration_collision(id INTEGER PRIMARY KEY);
          CREATE INDEX ix_mcp_oauth_codes_user_expires ON public.test_mcp_migration_collision(id);
        ''')
        run_wrapper(expected_success=False)
        tables = admin_psql("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relname IN ('mcp_oauth_clients','mcp_oauth_authorization_codes','mcp_oauth_grants','mcp_oauth_refresh_credentials');")
        journal = admin_psql("SELECT count(*) FROM public._prisma_migrations WHERE migration_name='202610200027_mcp_oauth';")
        assert tables.strip().splitlines()[-1] == '0' and journal.strip().splitlines()[-1] == '0', f'DDL failure left partial tables or journal: tables={tables!r}, journal={journal!r}'
        admin_psql('DROP TABLE public.test_mcp_migration_collision;')
        print('PASS induced DDL failure rolls back tables and journal', flush=True)

        admin_psql('CREATE TABLE public.mcp_oauth_clients(client_id TEXT PRIMARY KEY);')
        run_wrapper(expected_success=False)
        print('PASS unjournaled MCP relation is rejected', flush=True)
        print('Owned admin PostgreSQL migration wrapper checks passed.', flush=True)
    finally:
        owned.close()


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(f'Owned admin migration check failed ({type(error).__name__}: {str(error)[:240]}).', file=sys.stderr, flush=True)
        sys.exit(1)
