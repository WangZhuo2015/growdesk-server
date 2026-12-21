#!/usr/bin/env python3
"""Exercise the targeted GPT effort migration against disposable PostgreSQL."""
import hashlib
import importlib.util
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
NAME = '202611180028_llm_reasoning_effort'
CHECKSUM = 'c1d2c6bb00d9666caac88aed2e4f0b4c71303f4ed790a5652d344038fe53f47c'
PRIOR = '22e0ecd5a041cd9c5dd668ad2e43aff2e17f3862adc3855e59ebed55d00f50af'
MIGRATION = ROOT / 'prisma/migrations' / NAME / 'migration.sql'
WRAPPER = ROOT / 'deploy/gpt-effort-admin-migrate.sql'
spec = importlib.util.spec_from_file_location('owned', ROOT / 'scripts/go-integration.py')
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
owned = module.OwnedEnvironment()

def psql(sql, *, ok=True, target=None):
    args = ['docker', 'exec', '-u', 'postgres', '-i', owned.pg, 'psql', '-X', '-At',
            '-v', 'ON_ERROR_STOP=1', '-v', 'target_db=' + (target or owned.database),
            '-U', 'postgres', '-d', owned.database, '-f', '-']
    result = subprocess.run(args, input=sql, text=True, env=owned.env, capture_output=True)
    if (result.returncode == 0) != ok:
        lines = (result.stderr or result.stdout).strip().splitlines()
        raise AssertionError('unexpected psql status: ' + (lines[-1][:240] if lines else 'no output'))
    return result.stdout.strip()

def scalar(sql):
    return psql(sql).splitlines()[-1]

def main():
    assert hashlib.sha256(MIGRATION.read_bytes()).hexdigest() == CHECKSUM
    source = '\n'.join(x for x in MIGRATION.read_text().splitlines() if not x.startswith('--')).strip()
    wrapper = WRAPPER.read_text()
    assert source in wrapper.replace('public."llm_preferences"', '"llm_preferences"')
    try:
        owned.start()
        psql('''DROP TABLE IF EXISTS public.llm_preferences;
DROP TABLE IF EXISTS public._prisma_migrations;
CREATE TABLE public._prisma_migrations (id varchar(36) PRIMARY KEY, checksum varchar(64) NOT NULL,
 finished_at timestamptz, migration_name varchar(255) NOT NULL, logs text, rolled_back_at timestamptz,
 started_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP, applied_steps_count integer NOT NULL DEFAULT 0);
CREATE TABLE public.llm_preferences (user_id text NOT NULL, feature varchar(32) NOT NULL,
 source varchar(16) NOT NULL, profile_id varchar(100) NOT NULL, model_id varchar(200) NOT NULL,
 PRIMARY KEY(user_id, feature));
INSERT INTO public._prisma_migrations(id,checksum,finished_at,migration_name,applied_steps_count)
 VALUES ('test_prior',''' + "'" + PRIOR + "'" + ''',now(),'202610200026_llm_preferences',1);''')
        run = WRAPPER.read_text()
        psql(run, ok=False, target='test_wrong_database')
        psql('SET ROLE "' + owned.role + '";\n' + run, ok=False)
        assert scalar("SELECT count(*) FROM pg_attribute WHERE attrelid='public.llm_preferences'::regclass AND attname='reasoning_effort' AND NOT attisdropped") == '0'
        psql("UPDATE public._prisma_migrations SET checksum='test_wrong' WHERE migration_name='202610200026_llm_preferences';")
        psql(run, ok=False)
        psql("UPDATE public._prisma_migrations SET checksum='" + PRIOR + "' WHERE migration_name='202610200026_llm_preferences';")
        psql("INSERT INTO public._prisma_migrations(id,checksum,migration_name) VALUES ('test_unresolved','test','test_unresolved');")
        psql(run, ok=False)
        psql("DELETE FROM public._prisma_migrations WHERE id='test_unresolved';")
        psql('ALTER TABLE public.llm_preferences ADD COLUMN reasoning_effort varchar(16);')
        psql(run, ok=False)
        psql('ALTER TABLE public.llm_preferences DROP COLUMN reasoning_effort;')
        psql(run)
        assert scalar("SELECT count(*) FROM public._prisma_migrations WHERE migration_name='"+NAME+"' AND checksum='"+CHECKSUM+"' AND finished_at IS NOT NULL") == '1'
        psql(run)
        psql("INSERT INTO public.llm_preferences VALUES ('test_user','chat','api','test','test','none');", ok=False)
        psql("INSERT INTO public.llm_preferences VALUES ('test_user','chat','api','test','test','xhigh');")
        psql("INSERT INTO public.llm_preferences VALUES ('test_user','tips','api','test','test','max');", ok=False)
        psql("INSERT INTO public.llm_preferences VALUES ('test_user','voice','api','test','test','max');")
        psql('ALTER TABLE public.llm_preferences DROP CONSTRAINT llm_preferences_reasoning_effort_check; ALTER TABLE public.llm_preferences ADD CONSTRAINT llm_preferences_reasoning_effort_check CHECK (true);')
        psql(run, ok=False)
        psql('ALTER TABLE public.llm_preferences DROP CONSTRAINT llm_preferences_reasoning_effort_check; ALTER TABLE public.llm_preferences ADD CONSTRAINT llm_preferences_reasoning_effort_check CHECK (reasoning_effort IS NULL OR (reasoning_effort IN (\'low\',\'medium\',\'high\',\'xhigh\',\'max\') AND (reasoning_effort <> \'max\' OR feature IN (\'chat\',\'voice\'))));')
        psql("UPDATE public._prisma_migrations SET checksum='test_wrong' WHERE migration_name='"+NAME+"';")
        psql(run, ok=False)
        print('PASS migration and source checksum; first apply, idempotence, target/schema/checksum guards and constraint')
    finally:
        owned.close()
        print('PASS temporary PostgreSQL and Redis cleanup')

if __name__ == '__main__':
    main()
