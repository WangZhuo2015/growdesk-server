#!/usr/bin/env python3
"""Exercise the migration-026 admin wrapper on a disposable owned PostgreSQL 18."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_NAME = '202610200026_llm_preferences'
MIGRATION_SHA256 = '22e0ecd5a041cd9c5dd668ad2e43aff2e17f3862adc3855e59ebed55d00f50af'
MIGRATION = ROOT / 'prisma/migrations' / MIGRATION_NAME / 'migration.sql'
WRAPPER = ROOT / 'deploy/llm-preferences-admin-migrate.sql'

spec = importlib.util.spec_from_file_location('growdesk_owned_go_integration', ROOT / 'scripts/go-integration.py')
if spec is None or spec.loader is None:
    raise RuntimeError('cannot load owned PostgreSQL harness')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
owned = module.OwnedEnvironment()


def admin_psql(
    sql: str,
    *,
    expected_success: bool = True,
    target_db: str | None = None,
    app_role: str | None = None,
) -> str:
    args = [
        'docker', 'exec', '-u', 'postgres', '-i', owned.pg,
        'psql', '-X', '-At', '-v', 'ON_ERROR_STOP=1',
        '-v', 'target_db=' + (target_db or owned.database),
        '-v', 'app_role=' + (app_role or owned.role),
        '-U', 'postgres', '-d', owned.database, '-f', '-',
    ]
    result = subprocess.run(args, input=sql, text=True, env=owned.env, capture_output=True, check=False)
    if (result.returncode == 0) != expected_success:
        detail = (result.stderr or result.stdout).strip().splitlines()
        diagnostic = detail[-1][:240] if detail else 'no diagnostic'
        raise AssertionError(f'psql expected_success={expected_success}: {diagnostic}')
    return result.stdout + result.stderr


def run_wrapper(*, expected_success: bool, target_db: str | None = None, app_role: str | None = None) -> None:
    admin_psql(WRAPPER.read_text(encoding='utf-8'), expected_success=expected_success, target_db=target_db, app_role=app_role)


def scalar(sql: str) -> str:
    return admin_psql(sql).strip().splitlines()[-1]


def assert_wrapper_table_ddl_matches_source() -> None:
    source = MIGRATION.read_bytes()
    wrapper = WRAPPER.read_bytes()
    source_start = b'CREATE TABLE "llm_preferences" ('
    wrapper_start = b'CREATE TABLE public."llm_preferences" ('
    end = b'\n);'
    source_offset = source.index(source_start)
    wrapper_offset = wrapper.index(wrapper_start)
    source_end = source.index(end, source_offset) + len(end)
    wrapper_end = wrapper.index(end, wrapper_offset) + len(end)
    source_ddl = source[source_offset:source_end]
    wrapper_ddl = wrapper[wrapper_offset:wrapper_end]
    unqualified_wrapper_ddl = wrapper_ddl.replace(
        b'CREATE TABLE public."llm_preferences" (',
        b'CREATE TABLE "llm_preferences" (',
        1,
    ).replace(b'REFERENCES public."users"', b'REFERENCES "users"', 1)
    if unqualified_wrapper_ddl != source_ddl:
        raise AssertionError('qualified wrapper table DDL differs from migration 026 after removing schema qualifiers')


def main() -> None:
    source_sha = hashlib.sha256(MIGRATION.read_bytes()).hexdigest()
    if source_sha != MIGRATION_SHA256:
        raise AssertionError(f'raw migration byte checksum changed: expected {MIGRATION_SHA256}, got {source_sha}')
    wrapper_text = WRAPPER.read_text(encoding='utf-8')
    if MIGRATION_SHA256 not in wrapper_text:
        raise AssertionError('admin wrapper does not pin the raw migration byte checksum')
    assert_wrapper_table_ddl_matches_source()
    print(f'PASS migration 026 raw-byte SHA-256 is pinned ({MIGRATION_SHA256})', flush=True)
    print('PASS qualified wrapper table DDL matches source migration bytes after removing only schema qualifiers', flush=True)

    try:
        owned.start()
        # Reset only the isolated target table and its synthetic Prisma journal.
        admin_psql('''
          DROP TABLE IF EXISTS public.llm_preferences;
          DROP TABLE IF EXISTS public._prisma_migrations;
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
        schema_acl_before = scalar("SELECT COALESCE(nspacl::text, 'NULL') FROM pg_namespace WHERE nspname='public';")
        admin_psql('ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT ALL ON TABLES TO :"app_role";')
        default_table_acl_sql = (
            "SELECT COALESCE(d.defaclacl::text, 'NULL') FROM pg_default_acl d "
            "WHERE d.defaclrole=(SELECT oid FROM pg_roles WHERE rolname='postgres') "
            "AND d.defaclnamespace=(SELECT oid FROM pg_namespace WHERE nspname='public') "
            "AND d.defaclobjtype='r';"
        )
        default_table_acl_before = scalar(default_table_acl_sql)
        inherited_app_acl = scalar(
            "SELECT string_agg(acl.privilege_type, ',' ORDER BY acl.privilege_type) "
            "FROM pg_default_acl d CROSS JOIN LATERAL aclexplode(d.defaclacl) acl "
            "WHERE d.defaclrole=(SELECT oid FROM pg_roles WHERE rolname='postgres') "
            "AND d.defaclnamespace=(SELECT oid FROM pg_namespace WHERE nspname='public') "
            "AND d.defaclobjtype='r' "
            "AND acl.grantee=(SELECT oid FROM pg_roles WHERE rolname=:'app_role') "
            "AND NOT acl.is_grantable;"
        )
        assert inherited_app_acl == 'DELETE,INSERT,MAINTAIN,REFERENCES,SELECT,TRIGGER,TRUNCATE,UPDATE', (
            f'test setup did not grant all PostgreSQL 18 table privileges by default: {inherited_app_acl}'
        )
        print('PASS isolated postgres default ACL grants all table privileges to the runtime role', flush=True)
        owned.sql('''
          CREATE FUNCTION public.pg_advisory_xact_lock(integer, integer)
          RETURNS void LANGUAGE plpgsql AS $shadow$
          BEGIN RAISE EXCEPTION 'public pg_advisory_xact_lock shadow was invoked'; END
          $shadow$;
          CREATE FUNCTION public.set_config(text, text, boolean)
          RETURNS text LANGUAGE plpgsql AS $shadow$
          BEGIN RAISE EXCEPTION 'public set_config shadow was invoked'; END
          $shadow$;
        ''')

        run_wrapper(expected_success=True)
        owned.sql('DROP FUNCTION public.pg_advisory_xact_lock(integer, integer); DROP FUNCTION public.set_config(text, text, boolean);')
        print('PASS app-role-created public shadow builtins were not invoked', flush=True)
        print('PASS first apply creates the preference table and migration journal row', flush=True)
        schema_acl_after_first = scalar("SELECT COALESCE(nspacl::text, 'NULL') FROM pg_namespace WHERE nspname='public';")
        assert schema_acl_after_first == schema_acl_before, 'wrapper changed public schema ACL during first apply'
        assert scalar(default_table_acl_sql) == default_table_acl_before, 'wrapper changed postgres public table default ACL during first apply'

        journal = scalar(
            "SELECT checksum || '|' || applied_steps_count || '|' || count(*) OVER () "
            "FROM public._prisma_migrations WHERE migration_name='202610200026_llm_preferences' "
            "AND finished_at IS NOT NULL AND rolled_back_at IS NULL;"
        )
        assert journal == f'{MIGRATION_SHA256}|1|1', f'unexpected Prisma journal row: {journal}'
        assert scalar("SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_name='llm_preferences';") == '1'
        print('PASS one successful journal row records the exact raw source checksum', flush=True)

        expected_app_acl = 'DELETE,INSERT,SELECT,UPDATE'
        app_acl = scalar(
            "SELECT string_agg(acl.privilege_type, ',' ORDER BY acl.privilege_type) "
            "FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) acl "
            f"WHERE c.oid='public.llm_preferences'::regclass AND acl.grantee=(SELECT oid FROM pg_roles WHERE rolname='{owned.role}') "
            "AND NOT acl.is_grantable;"
        )
        assert app_acl == expected_app_acl, f'app role has unexpected direct table ACL: {app_acl}'
        public_acl_count = scalar(
            "SELECT count(*) FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) acl "
            "WHERE c.oid='public.llm_preferences'::regclass AND acl.grantee=0;"
        )
        assert public_acl_count == '0', f'PUBLIC has table privileges: {public_acl_count}'
        print('PASS only SELECT/INSERT/UPDATE/DELETE are granted directly to the runtime role; PUBLIC is denied', flush=True)

        run_wrapper(expected_success=True)
        assert scalar("SELECT count(*) FROM public._prisma_migrations WHERE migration_name='202610200026_llm_preferences' AND finished_at IS NOT NULL AND rolled_back_at IS NULL;") == '1'
        assert scalar("SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_name='llm_preferences';") == '1'
        assert scalar("SELECT COALESCE(nspacl::text, 'NULL') FROM pg_namespace WHERE nspname='public';") == schema_acl_before
        assert scalar(default_table_acl_sql) == default_table_acl_before
        print('PASS repeat apply is idempotent and leaves schema/default table ACLs unchanged', flush=True)

        run_wrapper(expected_success=False, target_db='test_llm_wrong_database')
        print('PASS wrong explicit target database is rejected', flush=True)
        run_wrapper(expected_success=False, app_role='postgres')
        print('PASS superuser runtime role is rejected', flush=True)
        missing_role = 'test_missing_role_' + owned.owner
        run_wrapper(expected_success=False, app_role=missing_role)
        print('PASS missing runtime role is rejected', flush=True)

        admin_psql(f"UPDATE public._prisma_migrations SET checksum=repeat('0',64) WHERE migration_name='{MIGRATION_NAME}';")
        run_wrapper(expected_success=False)
        admin_psql(f"UPDATE public._prisma_migrations SET checksum='{MIGRATION_SHA256}' WHERE migration_name='{MIGRATION_NAME}';")
        print('PASS mismatched Prisma journal checksum is rejected', flush=True)

        admin_psql('DROP TABLE public.llm_preferences;')
        run_wrapper(expected_success=False)
        print('PASS successful journal with a missing table is rejected', flush=True)

        admin_psql(f"DELETE FROM public._prisma_migrations WHERE migration_name='{MIGRATION_NAME}'; CREATE TABLE public.llm_preferences (user_id TEXT);")
        run_wrapper(expected_success=False)
        assert scalar("SELECT count(*) FROM public.llm_preferences;") == '0'
        assert scalar(f"SELECT count(*) FROM public._prisma_migrations WHERE migration_name='{MIGRATION_NAME}';") == '0'
        admin_psql('DROP TABLE public.llm_preferences;')
        print('PASS unjournaled orphan table is rejected without modifying it', flush=True)

        # The pkey index collision happens after CREATE TABLE has begun. A
        # failed psql script closes the transaction; neither table nor journal
        # may survive the actual PostgreSQL DDL error.
        admin_psql('''
          CREATE TABLE public.test_llm_migration_collision (id INTEGER PRIMARY KEY);
          CREATE INDEX llm_preferences_pkey ON public.test_llm_migration_collision(id);
        ''')
        run_wrapper(expected_success=False)
        remaining_table = scalar("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relname='llm_preferences' AND c.relkind='r';")
        remaining_journal = scalar(f"SELECT count(*) FROM public._prisma_migrations WHERE migration_name='{MIGRATION_NAME}';")
        assert remaining_table == '0' and remaining_journal == '0', (
            f'DDL failure left partial state: table={remaining_table}, journal={remaining_journal}'
        )
        admin_psql('DROP TABLE public.test_llm_migration_collision;')
        print('PASS induced mid-DDL index-name collision rolls back table and journal', flush=True)
        assert scalar("SELECT COALESCE(nspacl::text, 'NULL') FROM pg_namespace WHERE nspname='public';") == schema_acl_before
        assert scalar(default_table_acl_sql) == default_table_acl_before
        print('PASS success and negative paths leave public schema/default table ACLs unchanged', flush=True)
        print('Owned PostgreSQL 18 LLM preferences admin migration checks passed.', flush=True)
    finally:
        owned.close()
        remaining = subprocess.run(
            ['docker', 'ps', '-aq', '--filter', 'label=growdesk.test.owner=' + owned.owner],
            text=True,
            env=owned.env,
            capture_output=True,
            check=True,
        ).stdout.strip()
        if remaining:
            raise AssertionError('owned PostgreSQL/Redis containers remain after cleanup')
        print('PASS owned PostgreSQL 18 and Redis test containers are removed', flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        detail = str(error).replace('\n', ' ')[:240]
        print(f'Owned migration check failed ({type(error).__name__}: {detail}).', file=sys.stderr, flush=True)
        sys.exit(1)
