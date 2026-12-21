\set ON_ERROR_STOP on
-- Only migration 202611180028_llm_reasoning_effort.
-- psql -X -v ON_ERROR_STOP=1 -v target_db=<explicit-db> -d <same-db> -f deploy/gpt-effort-admin-migrate.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog, public;
SELECT set_config('growdesk.gpt_effort_target_db', :'target_db', true);
CREATE TEMP TABLE gpt_effort_expected_constraint (
  reasoning_effort varchar(16),
  feature varchar(32),
  CONSTRAINT gpt_effort_expected CHECK (reasoning_effort IS NULL OR (reasoning_effort IN ('low', 'medium', 'high', 'xhigh', 'max')
    AND (reasoning_effort <> 'max' OR feature IN ('chat', 'voice'))))
) ON COMMIT DROP;

DO $guard$
DECLARE
  target_migration constant text := '202611180028_llm_reasoning_effort';
  expected_checksum constant text := 'c1d2c6bb00d9666caac88aed2e4f0b4c71303f4ed790a5652d344038fe53f47c';
  prior_checksum constant text := '22e0ecd5a041cd9c5dd668ad2e43aff2e17f3862adc3855e59ebed55d00f50af';
  journal_count integer;
  column_count integer;
  constraint_count integer;
  expected_expression text;
  actual_expression text;
BEGIN
  IF current_database() <> current_setting('growdesk.gpt_effort_target_db') THEN
    RAISE EXCEPTION 'Target database does not match explicit target_db';
  END IF;
  IF current_user <> 'postgres' THEN
    RAISE EXCEPTION 'Migration requires postgres administrative identity';
  END IF;
  IF to_regclass('public.llm_preferences') IS NULL OR to_regclass('public._prisma_migrations') IS NULL THEN
    RAISE EXCEPTION 'Expected existing preferences table and Prisma journal';
  END IF;
  IF (SELECT relkind FROM pg_class WHERE oid = 'public.llm_preferences'::regclass) <> 'r'
    OR (SELECT relkind FROM pg_class WHERE oid = 'public._prisma_migrations'::regclass) <> 'r' THEN
    RAISE EXCEPTION 'Preferences and migration journal must be regular tables';
  END IF;
  IF (SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = 'public.llm_preferences'::regclass) <> 'postgres'
    OR (SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = 'public._prisma_migrations'::regclass) <> 'postgres' THEN
    RAISE EXCEPTION 'Unexpected table or migration journal ownership';
  END IF;
  IF (SELECT count(*) FROM public._prisma_migrations WHERE migration_name = '202610200026_llm_preferences') <> 1
    OR (SELECT count(*) FROM public._prisma_migrations WHERE migration_name = '202610200026_llm_preferences'
      AND checksum = prior_checksum AND finished_at IS NOT NULL AND rolled_back_at IS NULL) <> 1 THEN
    RAISE EXCEPTION 'Required base migration is absent or has an unexpected checksum';
  END IF;
  IF EXISTS (SELECT 1 FROM public._prisma_migrations WHERE finished_at IS NULL AND rolled_back_at IS NULL) THEN
    RAISE EXCEPTION 'An unresolved migration exists';
  END IF;
  SELECT count(*) INTO journal_count FROM public._prisma_migrations WHERE _prisma_migrations.migration_name = target_migration;
  SELECT count(*) INTO column_count FROM pg_attribute WHERE attrelid = 'public.llm_preferences'::regclass
    AND attname = 'reasoning_effort' AND attnum > 0 AND NOT attisdropped;
  SELECT count(*) INTO constraint_count FROM pg_constraint WHERE conrelid = 'public.llm_preferences'::regclass
    AND conname = 'llm_preferences_reasoning_effort_check';
  IF journal_count = 0 AND column_count = 0 AND constraint_count = 0 THEN
    PERFORM set_config('growdesk.gpt_effort_skip', 'false', true);
    RETURN;
  END IF;
  IF journal_count <> 1 OR column_count <> 1 OR constraint_count <> 1 OR
    NOT EXISTS (SELECT 1 FROM public._prisma_migrations WHERE _prisma_migrations.migration_name = target_migration
      AND checksum = expected_checksum AND finished_at IS NOT NULL AND rolled_back_at IS NULL) THEN
    RAISE EXCEPTION 'Migration journal and schema are inconsistent';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'public.llm_preferences'::regclass
      AND attname = 'reasoning_effort' AND format_type(atttypid, atttypmod) = 'character varying(16)'
      AND NOT attnotnull AND NOT atthasdef AND NOT attisdropped) THEN
    RAISE EXCEPTION 'Existing effort column has an unexpected definition';
  END IF;
  SELECT pg_get_expr(conbin, conrelid) INTO expected_expression FROM pg_constraint
    WHERE conrelid = 'pg_temp.gpt_effort_expected_constraint'::regclass AND conname = 'gpt_effort_expected';
  SELECT pg_get_expr(conbin, conrelid) INTO actual_expression FROM pg_constraint
    WHERE conrelid = 'public.llm_preferences'::regclass AND conname = 'llm_preferences_reasoning_effort_check'
      AND contype = 'c' AND convalidated;
  IF actual_expression IS DISTINCT FROM expected_expression THEN
    RAISE EXCEPTION 'Existing effort constraint has an unexpected definition';
  END IF;
  PERFORM set_config('growdesk.gpt_effort_skip', 'true', true);
END
$guard$;

SELECT current_setting('growdesk.gpt_effort_skip')::boolean AS skip_gpt_effort_migration \gset
\if :skip_gpt_effort_migration
\echo Migration 202611180028_llm_reasoning_effort already applied and verified.
\else
ALTER TABLE public."llm_preferences" ADD COLUMN "reasoning_effort" VARCHAR(16);
ALTER TABLE public."llm_preferences" ADD CONSTRAINT "llm_preferences_reasoning_effort_check"
    CHECK ("reasoning_effort" IS NULL OR ("reasoning_effort" IN ('low', 'medium', 'high', 'xhigh', 'max')
        AND ("reasoning_effort" <> 'max' OR "feature" IN ('chat', 'voice'))));
INSERT INTO public._prisma_migrations
  (id, checksum, finished_at, migration_name, logs, started_at, applied_steps_count)
VALUES
  (gen_random_uuid()::text, 'c1d2c6bb00d9666caac88aed2e4f0b4c71303f4ed790a5652d344038fe53f47c', clock_timestamp(),
   '202611180028_llm_reasoning_effort', NULL, transaction_timestamp(), 1);
\endif
COMMIT;
