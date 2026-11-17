\set ON_ERROR_STOP on
-- Generated for migration 202610200026_llm_preferences only.
-- Invoke with: psql -X -v ON_ERROR_STOP=1 -v target_db=<explicit-db> -v app_role=<runtime-role> -d <same-db> -f this-file
-- The source migration's exact-byte SHA-256 is pinned below; this wrapper only applies that one table.

BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
-- Catalog builtins must win name resolution even if a runtime role can create in public.
-- Every application relation used below is schema-qualified explicitly.
SET LOCAL search_path TO pg_catalog, pg_temp;
SELECT pg_advisory_xact_lock(1196576599, 26);
SELECT set_config('growdesk.llm_preferences_target_db', :'target_db', true);
SELECT set_config('growdesk.llm_preferences_app_role', :'app_role', true);
SELECT set_config('growdesk.llm_preferences_checksum', '22e0ecd5a041cd9c5dd668ad2e43aff2e17f3862adc3855e59ebed55d00f50af', true);

DO $llm_preferences_guard$
DECLARE
  expected_db text := current_setting('growdesk.llm_preferences_target_db');
  app_role text := current_setting('growdesk.llm_preferences_app_role');
  expected_checksum text := current_setting('growdesk.llm_preferences_checksum');
  app_role_superuser boolean;
  schema_owner text;
  journal_owner text;
  journal_kind "char";
  untrusted_create boolean;
  missing_journal_columns text[];
  journal_count bigint;
  mismatched_count bigint;
  successful_count bigint;
  unresolved_count bigint;
  preference_table_count bigint;
  invalid_relation_count bigint;
  table_owner text;
  column_count bigint;
  invalid_column_count bigint;
  constraint_count bigint;
  valid_primary_key_count bigint;
  valid_foreign_key_count bigint;
  valid_check_count bigint;
  index_count bigint;
  valid_primary_index_count bigint;
  feature_check_values text[];
  source_check_values text[];
BEGIN
  IF current_user <> 'postgres' THEN
    RAISE EXCEPTION 'LLM preferences admin migration requires current_user=postgres';
  END IF;
  IF current_database() <> expected_db THEN
    RAISE EXCEPTION 'Connected database does not match explicitly supplied target_db';
  END IF;

  SELECT r.rolsuper INTO app_role_superuser
  FROM pg_roles r WHERE r.rolname = app_role;
  IF app_role IS NULL OR app_role = '' OR app_role_superuser IS DISTINCT FROM false THEN
    RAISE EXCEPTION 'The explicit LLM preferences runtime app_role must exist and be a non-superuser role';
  END IF;

  SELECT pg_get_userbyid(n.nspowner), EXISTS (
    SELECT 1
    FROM aclexplode(COALESCE(n.nspacl, acldefault('n', n.nspowner))) acl
    WHERE acl.privilege_type = 'CREATE'
      AND acl.grantee NOT IN (
        n.nspowner,
        (SELECT oid FROM pg_roles WHERE rolname = app_role),
        COALESCE((SELECT oid FROM pg_roles WHERE rolname = 'pg_database_owner'), n.nspowner),
        COALESCE((SELECT oid FROM pg_roles WHERE rolname = 'postgres'), n.nspowner)
      )
  )
  INTO schema_owner, untrusted_create
  FROM pg_namespace n
  WHERE n.nspname = 'public';
  IF schema_owner IS NULL OR schema_owner NOT IN ('postgres', 'pg_database_owner')
     OR untrusted_create THEN
    RAISE EXCEPTION 'public schema is not trusted for this migration';
  END IF;

  SELECT c.relkind, pg_get_userbyid(c.relowner)
  INTO journal_kind, journal_owner
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'public' AND c.relname = '_prisma_migrations';
  IF journal_kind IS DISTINCT FROM 'r' OR journal_owner IS DISTINCT FROM 'postgres' THEN
    RAISE EXCEPTION 'public._prisma_migrations must be a regular table owned by postgres';
  END IF;

  SELECT array_agg(required.column_name)
  INTO missing_journal_columns
  FROM unnest(ARRAY[
    'id', 'checksum', 'finished_at', 'migration_name', 'logs',
    'rolled_back_at', 'started_at', 'applied_steps_count'
  ]::text[]) AS required(column_name)
  WHERE NOT EXISTS (
    SELECT 1 FROM information_schema.columns c
    WHERE c.table_schema = 'public' AND c.table_name = '_prisma_migrations'
      AND c.column_name = required.column_name
  );
  IF COALESCE(cardinality(missing_journal_columns), 0) > 0 THEN
    RAISE EXCEPTION 'public._prisma_migrations has an incompatible schema';
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM pg_class t JOIN pg_namespace n ON n.oid = t.relnamespace
    JOIN pg_constraint k ON k.conrelid = t.oid AND k.contype = 'p'
    WHERE n.nspname = 'public' AND t.relname = 'users' AND t.relkind = 'r'
      AND ARRAY(
        SELECT a.attname::text FROM unnest(k.conkey) WITH ORDINALITY key(attnum, ord)
        JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = key.attnum
        ORDER BY key.ord
      )::text[] = ARRAY['id']::text[]
  ) THEN
    RAISE EXCEPTION 'Required public.users primary key is missing';
  END IF;

  SELECT count(*) FILTER (WHERE c.relkind = 'r'),
         count(*) FILTER (WHERE c.relkind <> 'r')
  INTO preference_table_count, invalid_relation_count
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'public' AND c.relname = 'llm_preferences';
  IF invalid_relation_count > 0 THEN
    RAISE EXCEPTION 'public.llm_preferences exists but is not a regular table';
  END IF;

  SELECT count(*),
         count(*) FILTER (WHERE checksum <> expected_checksum),
         count(*) FILTER (WHERE finished_at IS NOT NULL AND rolled_back_at IS NULL),
         count(*) FILTER (WHERE finished_at IS NULL AND rolled_back_at IS NULL)
  INTO journal_count, mismatched_count, successful_count, unresolved_count
  FROM public._prisma_migrations
  WHERE migration_name = '202610200026_llm_preferences';
  IF mismatched_count > 0 THEN
    RAISE EXCEPTION 'Prisma journal checksum does not match migration 26';
  END IF;

  IF successful_count = 1 THEN
    IF unresolved_count > 0 OR preference_table_count <> 1 THEN
      RAISE EXCEPTION 'Prisma journal and LLM preferences table are inconsistent';
    END IF;

    SELECT pg_get_userbyid(c.relowner) INTO table_owner
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relname = 'llm_preferences' AND c.relkind = 'r';
    IF table_owner IS DISTINCT FROM 'postgres' THEN
      RAISE EXCEPTION 'public.llm_preferences must be owned by postgres';
    END IF;

    SELECT count(*), count(*) FILTER (WHERE NOT (
      (column_name = 'user_id' AND data_type = 'text' AND is_nullable = 'NO') OR
      (column_name = 'feature' AND data_type = 'character varying' AND character_maximum_length = 32 AND is_nullable = 'NO') OR
      (column_name = 'source' AND data_type = 'character varying' AND character_maximum_length = 16 AND is_nullable = 'NO') OR
      (column_name = 'profile_id' AND data_type = 'character varying' AND character_maximum_length = 100 AND is_nullable = 'NO') OR
      (column_name = 'model_id' AND data_type = 'character varying' AND character_maximum_length = 200 AND is_nullable = 'NO') OR
      (column_name IN ('created_at', 'updated_at') AND data_type = 'timestamp with time zone' AND datetime_precision = 3 AND is_nullable = 'NO' AND column_default = 'CURRENT_TIMESTAMP')
    ))
    INTO column_count, invalid_column_count
    FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'llm_preferences';
    IF column_count <> 7 OR invalid_column_count <> 0 THEN
      RAISE EXCEPTION 'public.llm_preferences columns do not match migration 26';
    END IF;

    SELECT count(*) INTO constraint_count
    FROM pg_constraint k
    WHERE k.conrelid = 'public.llm_preferences'::regclass
      AND k.contype IN ('p', 'f', 'c');
    SELECT count(*) INTO valid_primary_key_count
    FROM pg_constraint k
    WHERE k.conrelid = 'public.llm_preferences'::regclass
      AND k.contype = 'p' AND k.conname = 'llm_preferences_pkey' AND k.convalidated
      AND ARRAY(
        SELECT a.attname::text FROM unnest(k.conkey) WITH ORDINALITY key(attnum, ord)
        JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = key.attnum
        ORDER BY key.ord
      )::text[] = ARRAY['user_id', 'feature']::text[];
    SELECT count(*) INTO valid_foreign_key_count
    FROM pg_constraint k
    JOIN pg_class target ON target.oid = k.confrelid
    JOIN pg_namespace target_ns ON target_ns.oid = target.relnamespace
    WHERE k.conrelid = 'public.llm_preferences'::regclass
      AND k.contype = 'f' AND k.conname = 'llm_preferences_user_id_fkey' AND k.convalidated
      AND target_ns.nspname = 'public' AND target.relname = 'users'
      AND k.confdeltype = 'c' AND k.confupdtype = 'c'
      AND ARRAY(
        SELECT a.attname::text FROM unnest(k.conkey) WITH ORDINALITY key(attnum, ord)
        JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = key.attnum
        ORDER BY key.ord
      )::text[] = ARRAY['user_id']::text[]
      AND ARRAY(
        SELECT a.attname::text FROM unnest(k.confkey) WITH ORDINALITY key(attnum, ord)
        JOIN pg_attribute a ON a.attrelid = target.oid AND a.attnum = key.attnum
        ORDER BY key.ord
      )::text[] = ARRAY['id']::text[];
    SELECT count(*) INTO valid_check_count
    FROM pg_constraint k
    WHERE k.conrelid = 'public.llm_preferences'::regclass
      AND k.contype = 'c' AND k.convalidated
      AND k.conname IN ('llm_preferences_feature_check', 'llm_preferences_source_check');
    SELECT ARRAY(
      SELECT captured.values[1]
      FROM pg_constraint k
      CROSS JOIN LATERAL regexp_matches(pg_get_constraintdef(k.oid), '''([^'']+)''', 'g')
        WITH ORDINALITY AS captured(values, ordinality)
      WHERE k.conrelid = 'public.llm_preferences'::regclass
        AND k.contype = 'c' AND k.conname = 'llm_preferences_feature_check'
      ORDER BY captured.ordinality
    ) INTO feature_check_values;
    SELECT ARRAY(
      SELECT captured.values[1]
      FROM pg_constraint k
      CROSS JOIN LATERAL regexp_matches(pg_get_constraintdef(k.oid), '''([^'']+)''', 'g')
        WITH ORDINALITY AS captured(values, ordinality)
      WHERE k.conrelid = 'public.llm_preferences'::regclass
        AND k.contype = 'c' AND k.conname = 'llm_preferences_source_check'
      ORDER BY captured.ordinality
    ) INTO source_check_values;
    SELECT count(*), count(*) FILTER (WHERE i.indisprimary AND i.indisvalid AND idx.relname = 'llm_preferences_pkey')
    INTO index_count, valid_primary_index_count
    FROM pg_index i JOIN pg_class idx ON idx.oid = i.indexrelid
    WHERE i.indrelid = 'public.llm_preferences'::regclass;
    IF constraint_count <> 4 OR valid_primary_key_count <> 1
       OR valid_foreign_key_count <> 1 OR valid_check_count <> 2
       OR feature_check_values IS DISTINCT FROM ARRAY[
         'chat', 'daily_summary', 'tips', 'record_parse', 'nutrition_parse',
         'search', 'growth_ocr', 'medical_ocr', 'voice'
       ]::text[]
       OR source_check_values IS DISTINCT FROM ARRAY['api', 'chatgpt']::text[]
       OR index_count <> 1 OR valid_primary_index_count <> 1 THEN
      RAISE EXCEPTION 'public.llm_preferences constraints do not match migration 26';
    END IF;

    PERFORM set_config('growdesk.llm_preferences_skip', 'true', true);
  ELSIF journal_count = 0 AND preference_table_count = 0 THEN
    PERFORM set_config('growdesk.llm_preferences_skip', 'false', true);
  ELSE
    RAISE EXCEPTION 'LLM preferences table exists without a matching successful journal entry';
  END IF;
END
$llm_preferences_guard$;

SELECT current_setting('growdesk.llm_preferences_skip')::boolean AS skip_llm_preferences_migration \gset
\if :skip_llm_preferences_migration
\echo Migration 202610200026_llm_preferences already applied with matching checksum and table; skipped.
\else
CREATE TABLE public."llm_preferences" (
    "user_id" TEXT NOT NULL,
    "feature" VARCHAR(32) NOT NULL,
    "source" VARCHAR(16) NOT NULL,
    "profile_id" VARCHAR(100) NOT NULL,
    "model_id" VARCHAR(200) NOT NULL,
    "created_at" TIMESTAMPTZ(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "updated_at" TIMESTAMPTZ(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "llm_preferences_pkey" PRIMARY KEY ("user_id", "feature"),
    CONSTRAINT "llm_preferences_user_id_fkey" FOREIGN KEY ("user_id")
        REFERENCES public."users"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "llm_preferences_feature_check" CHECK ("feature" IN (
        'chat', 'daily_summary', 'tips', 'record_parse', 'nutrition_parse',
        'search', 'growth_ocr', 'medical_ocr', 'voice'
    )),
    CONSTRAINT "llm_preferences_source_check" CHECK ("source" IN ('api', 'chatgpt'))
);

INSERT INTO public._prisma_migrations
  (id, checksum, finished_at, migration_name, logs, started_at, applied_steps_count)
VALUES
  (gen_random_uuid()::text, current_setting('growdesk.llm_preferences_checksum'), clock_timestamp(),
   '202610200026_llm_preferences', NULL, transaction_timestamp(), 1);
\endif

DO $llm_preferences_runtime_grants$
DECLARE
  app_role text := current_setting('growdesk.llm_preferences_app_role');
BEGIN
  REVOKE ALL ON TABLE public.llm_preferences FROM PUBLIC;
  EXECUTE format(
    'REVOKE ALL ON TABLE public.llm_preferences FROM %I',
    app_role
  );
  EXECUTE format(
    'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.llm_preferences TO %I',
    app_role
  );
END
$llm_preferences_runtime_grants$;

DO $llm_preferences_acl_guard$
DECLARE
  app_role_oid oid := (SELECT oid FROM pg_roles WHERE rolname = current_setting('growdesk.llm_preferences_app_role'));
  table_owner_oid oid := (SELECT relowner FROM pg_class WHERE oid = 'public.llm_preferences'::regclass);
  app_dml_count bigint;
  app_extra_count bigint;
  app_grant_option_count bigint;
  public_grant_count bigint;
  other_role_grant_count bigint;
BEGIN
  SELECT count(*) FILTER (WHERE acl.grantee = app_role_oid AND acl.privilege_type IN ('SELECT', 'INSERT', 'UPDATE', 'DELETE')),
         count(*) FILTER (WHERE acl.grantee = app_role_oid AND acl.privilege_type NOT IN ('SELECT', 'INSERT', 'UPDATE', 'DELETE')),
         count(*) FILTER (WHERE acl.grantee = app_role_oid AND acl.is_grantable),
         count(*) FILTER (WHERE acl.grantee = 0),
         count(*) FILTER (WHERE acl.grantee NOT IN (0, app_role_oid, table_owner_oid))
  INTO app_dml_count, app_extra_count, app_grant_option_count, public_grant_count, other_role_grant_count
  FROM pg_class c
  CROSS JOIN LATERAL aclexplode(COALESCE(c.relacl, acldefault('r', c.relowner))) acl
  WHERE c.oid = 'public.llm_preferences'::regclass;

  IF app_dml_count <> 4 OR app_extra_count <> 0 OR app_grant_option_count <> 0
     OR public_grant_count <> 0 OR other_role_grant_count <> 0 THEN
    RAISE EXCEPTION 'public.llm_preferences ACL is broader than the runtime DML grant';
  END IF;
END
$llm_preferences_acl_guard$;

COMMIT;
