\set ON_ERROR_STOP on
-- Generated for migration 202610200027_mcp_oauth only.
-- Invoke with: psql -X -v ON_ERROR_STOP=1 -v target_db=<explicit-db> -v app_role=<runtime-role> -d <same-db> -f this-file
-- Both arguments are injected as SQL-quoted literals; the role is then identifier-quoted inside PostgreSQL.

BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
SET LOCAL search_path TO public, pg_catalog, pg_temp;
SELECT pg_advisory_xact_lock(1196576599, 27);
SELECT set_config('growdesk.mcp_oauth_target_db', :'target_db', true);
SELECT set_config('growdesk.mcp_oauth_app_role', :'app_role', true);
SELECT set_config('growdesk.mcp_oauth_checksum', 'a041112a8078635050e70d0b61ac1b0d0d300b23589f8dabca1e398b88516af9', true);

DO $mcp_oauth_guard$
DECLARE
  expected_db text := current_setting('growdesk.mcp_oauth_target_db');
  app_role text := current_setting('growdesk.mcp_oauth_app_role');
  expected_checksum text := current_setting('growdesk.mcp_oauth_checksum');
  app_role_superuser boolean;
  schema_owner text;
  journal_owner text;
  journal_kind "char";
  untrusted_create boolean;
  missing_columns text[];
  journal_count bigint;
  mismatched_count bigint;
  successful_count bigint;
  unresolved_count bigint;
  mcp_table_count bigint;
  invalid_relation_count bigint;
  base_key record;
BEGIN
  IF current_user <> 'postgres' THEN
    RAISE EXCEPTION 'MCP OAuth admin migration requires current_user=postgres';
  END IF;
  IF current_database() <> expected_db THEN
    RAISE EXCEPTION 'Connected database does not match explicitly supplied target_db';
  END IF;
  SELECT r.rolsuper INTO app_role_superuser
  FROM pg_roles r WHERE r.rolname = app_role;
  IF app_role IS NULL OR app_role = '' OR app_role_superuser IS DISTINCT FROM false THEN
    RAISE EXCEPTION 'The explicit MCP runtime app_role must exist and be a non-superuser role';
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
  INTO missing_columns
  FROM unnest(ARRAY[
    'id', 'checksum', 'finished_at', 'migration_name', 'logs',
    'rolled_back_at', 'started_at', 'applied_steps_count'
  ]::text[]) AS required(column_name)
  WHERE NOT EXISTS (
    SELECT 1 FROM information_schema.columns c
    WHERE c.table_schema = 'public' AND c.table_name = '_prisma_migrations'
      AND c.column_name = required.column_name
  );
  IF COALESCE(cardinality(missing_columns), 0) > 0 THEN
    RAISE EXCEPTION 'public._prisma_migrations has an incompatible schema';
  END IF;

  FOR base_key IN
    SELECT * FROM (VALUES
      ('users', ARRAY['id']::text[]),
      ('families', ARRAY['id']::text[]),
      ('device_sessions', ARRAY['id']::text[]),
      ('babies', ARRAY['family_id', 'id']::text[])
    ) AS required(table_name, key_columns)
  LOOP
    IF to_regclass(format('public.%I', base_key.table_name)) IS NULL THEN
      RAISE EXCEPTION 'Required public base table is missing: %', base_key.table_name;
    END IF;
    IF NOT EXISTS (
      SELECT 1 FROM (
        SELECT k.conrelid AS table_oid,
               ARRAY(
                 SELECT a.attname::text FROM unnest(k.conkey) WITH ORDINALITY key(attnum, ord)
                 JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = key.attnum
                 ORDER BY key.ord
               )::text[] AS key_columns
        FROM pg_constraint k WHERE k.contype IN ('p', 'u')
        UNION ALL
        SELECT i.indrelid AS table_oid,
               ARRAY(
                 SELECT a.attname::text FROM unnest(i.indkey) WITH ORDINALITY key(attnum, ord)
                 JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = key.attnum
                 WHERE key.ord <= i.indnkeyatts ORDER BY key.ord
               )::text[] AS key_columns
        FROM pg_index i WHERE i.indisunique AND i.indisvalid AND i.indpred IS NULL
      ) available
      JOIN pg_class t ON t.oid = available.table_oid
      JOIN pg_namespace n ON n.oid = t.relnamespace
      WHERE n.nspname = 'public' AND t.relname = base_key.table_name
        AND available.key_columns = base_key.key_columns
    ) THEN
      RAISE EXCEPTION 'Required public base key is missing: %', base_key.table_name;
    END IF;
  END LOOP;

  SELECT count(*),
         count(*) FILTER (WHERE c.relkind <> 'r')
  INTO mcp_table_count, invalid_relation_count
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'public' AND c.relname = ANY(ARRAY[
    'mcp_oauth_clients', 'mcp_oauth_authorization_codes',
    'mcp_oauth_grants', 'mcp_oauth_refresh_credentials'
  ]::text[]);
  IF invalid_relation_count > 0 THEN
    RAISE EXCEPTION 'An MCP OAuth relation exists but is not a regular table';
  END IF;

  SELECT count(*),
         count(*) FILTER (WHERE checksum <> expected_checksum),
         count(*) FILTER (WHERE finished_at IS NOT NULL AND rolled_back_at IS NULL),
         count(*) FILTER (WHERE finished_at IS NULL AND rolled_back_at IS NULL)
  INTO journal_count, mismatched_count, successful_count, unresolved_count
  FROM public._prisma_migrations
  WHERE migration_name = '202610200027_mcp_oauth';
  IF mismatched_count > 0 THEN
    RAISE EXCEPTION 'Prisma journal checksum does not match migration 27';
  END IF;

  IF successful_count = 1 THEN
    IF unresolved_count > 0 OR mcp_table_count <> 4 THEN
      RAISE EXCEPTION 'Prisma journal and MCP OAuth tables are inconsistent';
    END IF;
    IF EXISTS (
      SELECT 1
      FROM (VALUES
        ('mcp_oauth_authorization_codes', 'mcp_oauth_authorization_codes_client_id_fkey', 'mcp_oauth_clients', ARRAY['client_id']::text[], ARRAY['client_id']::text[]),
        ('mcp_oauth_authorization_codes', 'mcp_oauth_authorization_codes_user_id_fkey', 'users', ARRAY['user_id']::text[], ARRAY['id']::text[]),
        ('mcp_oauth_authorization_codes', 'mcp_oauth_authorization_codes_session_id_fkey', 'device_sessions', ARRAY['session_id']::text[], ARRAY['id']::text[]),
        ('mcp_oauth_authorization_codes', 'mcp_oauth_authorization_codes_family_id_fkey', 'families', ARRAY['family_id']::text[], ARRAY['id']::text[]),
        ('mcp_oauth_authorization_codes', 'mcp_oauth_authorization_codes_family_id_baby_id_fkey', 'babies', ARRAY['family_id', 'baby_id']::text[], ARRAY['family_id', 'id']::text[]),
        ('mcp_oauth_grants', 'mcp_oauth_grants_client_id_fkey', 'mcp_oauth_clients', ARRAY['client_id']::text[], ARRAY['client_id']::text[]),
        ('mcp_oauth_grants', 'mcp_oauth_grants_user_id_fkey', 'users', ARRAY['user_id']::text[], ARRAY['id']::text[]),
        ('mcp_oauth_grants', 'mcp_oauth_grants_session_id_fkey', 'device_sessions', ARRAY['session_id']::text[], ARRAY['id']::text[]),
        ('mcp_oauth_grants', 'mcp_oauth_grants_family_id_fkey', 'families', ARRAY['family_id']::text[], ARRAY['id']::text[]),
        ('mcp_oauth_grants', 'mcp_oauth_grants_family_id_baby_id_fkey', 'babies', ARRAY['family_id', 'baby_id']::text[], ARRAY['family_id', 'id']::text[]),
        ('mcp_oauth_refresh_credentials', 'mcp_oauth_refresh_credentials_grant_id_fkey', 'mcp_oauth_grants', ARRAY['grant_id']::text[], ARRAY['id']::text[]),
        ('mcp_oauth_refresh_credentials', 'mcp_oauth_refresh_credentials_client_id_fkey', 'mcp_oauth_clients', ARRAY['client_id']::text[], ARRAY['client_id']::text[])
      ) AS fk_expected(child_table, constraint_name, target_table, child_columns, target_columns)
      LEFT JOIN pg_class child ON child.relname = fk_expected.child_table
      LEFT JOIN pg_namespace child_ns ON child_ns.oid = child.relnamespace AND child_ns.nspname = 'public'
      LEFT JOIN pg_constraint k ON k.conrelid = child.oid AND k.conname = fk_expected.constraint_name AND k.contype = 'f'
      LEFT JOIN pg_class target ON target.oid = k.confrelid
      LEFT JOIN pg_namespace target_ns ON target_ns.oid = target.relnamespace
      WHERE child_ns.oid IS NULL OR k.oid IS NULL OR NOT k.convalidated
         OR target_ns.nspname IS DISTINCT FROM 'public'
         OR target.relname IS DISTINCT FROM fk_expected.target_table
         OR ARRAY(
              SELECT a.attname::text FROM unnest(k.conkey) WITH ORDINALITY key(attnum, ord)
              JOIN pg_attribute a ON a.attrelid = child.oid AND a.attnum = key.attnum
              ORDER BY key.ord
            )::text[] IS DISTINCT FROM fk_expected.child_columns
         OR ARRAY(
              SELECT a.attname::text FROM unnest(k.confkey) WITH ORDINALITY key(attnum, ord)
              JOIN pg_attribute a ON a.attrelid = target.oid AND a.attnum = key.attnum
              ORDER BY key.ord
            )::text[] IS DISTINCT FROM fk_expected.target_columns
    ) THEN
      RAISE EXCEPTION 'MCP OAuth foreign keys do not match migration 27';
    END IF;
    PERFORM set_config('growdesk.mcp_oauth_skip', 'true', true);
  ELSIF journal_count = 0 AND mcp_table_count = 0 THEN
    PERFORM set_config('growdesk.mcp_oauth_skip', 'false', true);
  ELSE
    RAISE EXCEPTION 'MCP OAuth tables exist without a matching successful journal entry';
  END IF;
END
$mcp_oauth_guard$;

SELECT current_setting('growdesk.mcp_oauth_skip')::boolean AS skip_mcp_oauth_migration \gset
\if :skip_mcp_oauth_migration
\echo Migration 202610200027_mcp_oauth already applied with matching checksum and tables; skipped.
\else
CREATE TABLE "mcp_oauth_clients" (
    "client_id" TEXT NOT NULL,
    "client_name" VARCHAR(200) NOT NULL,
    "redirect_uris" TEXT[] NOT NULL,
    "token_endpoint_auth_method" VARCHAR(32) NOT NULL DEFAULT 'none',
    "client_secret_hash" CHAR(64),
    "scope" TEXT[] NOT NULL DEFAULT ARRAY['app:read', 'app:write', 'baby:read', 'baby:write']::TEXT[],
    "created_at" TIMESTAMPTZ(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT "mcp_oauth_clients_pkey" PRIMARY KEY ("client_id"),
    CONSTRAINT "mcp_oauth_clients_redirect_uris_check" CHECK (cardinality("redirect_uris") BETWEEN 1 AND 20),
    CONSTRAINT "mcp_oauth_clients_scope_check" CHECK (
        cardinality("scope") BETWEEN 1 AND 4
        AND "scope" <@ ARRAY['baby:read', 'baby:write', 'app:read', 'app:write']::TEXT[]
    ),
    CONSTRAINT "mcp_oauth_clients_auth_method_check" CHECK (
        ("token_endpoint_auth_method" = 'none' AND "client_secret_hash" IS NULL)
        OR ("token_endpoint_auth_method" IN ('client_secret_post', 'client_secret_basic') AND "client_secret_hash" IS NOT NULL)
    )
);

CREATE TABLE "mcp_oauth_authorization_codes" (
    "code_hash" CHAR(64) NOT NULL,
    "client_id" TEXT NOT NULL,
    "user_id" TEXT NOT NULL,
    "session_id" TEXT NOT NULL,
    "family_id" TEXT NOT NULL,
    "baby_id" TEXT NOT NULL,
    "redirect_uri" TEXT NOT NULL,
    "code_challenge" CHAR(43) NOT NULL,
    "scope" TEXT[] NOT NULL,
    "resource" TEXT NOT NULL,
    "state" TEXT,
    "expires_at" TIMESTAMPTZ(3) NOT NULL,
    "used_at" TIMESTAMPTZ(3),
    "created_at" TIMESTAMPTZ(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT "mcp_oauth_authorization_codes_pkey" PRIMARY KEY ("code_hash"),
    CONSTRAINT "mcp_oauth_authorization_codes_client_id_fkey" FOREIGN KEY ("client_id") REFERENCES "mcp_oauth_clients"("client_id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_authorization_codes_user_id_fkey" FOREIGN KEY ("user_id") REFERENCES "users"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_authorization_codes_session_id_fkey" FOREIGN KEY ("session_id") REFERENCES "device_sessions"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_authorization_codes_family_id_fkey" FOREIGN KEY ("family_id") REFERENCES "families"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_authorization_codes_family_id_baby_id_fkey" FOREIGN KEY ("family_id", "baby_id") REFERENCES "babies"("family_id", "id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_authorization_codes_scope_check" CHECK (
        cardinality("scope") BETWEEN 1 AND 4
        AND "scope" <@ ARRAY['baby:read', 'baby:write', 'app:read', 'app:write']::TEXT[]
    ),
    CONSTRAINT "mcp_oauth_authorization_codes_state_check" CHECK ("state" IS NULL OR length("state") <= 512)
);
CREATE INDEX "ix_mcp_oauth_codes_user_expires" ON "mcp_oauth_authorization_codes"("user_id", "expires_at");
CREATE INDEX "ix_mcp_oauth_codes_session_expires" ON "mcp_oauth_authorization_codes"("session_id", "expires_at");

CREATE TABLE "mcp_oauth_grants" (
    "id" UUID NOT NULL,
    "client_id" TEXT NOT NULL,
    "user_id" TEXT NOT NULL,
    "session_id" TEXT NOT NULL,
    "family_id" TEXT NOT NULL,
    "baby_id" TEXT NOT NULL,
    "scope" TEXT[] NOT NULL,
    "resource" TEXT NOT NULL,
    "created_at" TIMESTAMPTZ(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "expires_at" TIMESTAMPTZ(3) NOT NULL,
    "revoked_at" TIMESTAMPTZ(3),
    CONSTRAINT "mcp_oauth_grants_pkey" PRIMARY KEY ("id"),
    CONSTRAINT "mcp_oauth_grants_client_id_fkey" FOREIGN KEY ("client_id") REFERENCES "mcp_oauth_clients"("client_id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_grants_user_id_fkey" FOREIGN KEY ("user_id") REFERENCES "users"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_grants_session_id_fkey" FOREIGN KEY ("session_id") REFERENCES "device_sessions"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_grants_family_id_fkey" FOREIGN KEY ("family_id") REFERENCES "families"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_grants_family_id_baby_id_fkey" FOREIGN KEY ("family_id", "baby_id") REFERENCES "babies"("family_id", "id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_grants_scope_check" CHECK (
        cardinality("scope") BETWEEN 1 AND 4
        AND "scope" <@ ARRAY['baby:read', 'baby:write', 'app:read', 'app:write']::TEXT[]
    )
);
CREATE INDEX "ix_mcp_oauth_grants_user_live" ON "mcp_oauth_grants"("user_id", "revoked_at", "expires_at");
CREATE INDEX "ix_mcp_oauth_grants_session_live" ON "mcp_oauth_grants"("session_id", "revoked_at", "expires_at");
CREATE INDEX "ix_mcp_oauth_grants_baby_live" ON "mcp_oauth_grants"("family_id", "baby_id", "revoked_at");

CREATE TABLE "mcp_oauth_refresh_credentials" (
    "token_hash" CHAR(64) NOT NULL,
    "grant_id" UUID NOT NULL,
    "client_id" TEXT NOT NULL,
    "parent_token_hash" CHAR(64),
    "replaced_by_hash" CHAR(64),
    "created_at" TIMESTAMPTZ(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "expires_at" TIMESTAMPTZ(3) NOT NULL,
    "used_at" TIMESTAMPTZ(3),
    "revoked_at" TIMESTAMPTZ(3),
    CONSTRAINT "mcp_oauth_refresh_credentials_pkey" PRIMARY KEY ("token_hash"),
    CONSTRAINT "mcp_oauth_refresh_credentials_grant_id_fkey" FOREIGN KEY ("grant_id") REFERENCES "mcp_oauth_grants"("id") ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT "mcp_oauth_refresh_credentials_client_id_fkey" FOREIGN KEY ("client_id") REFERENCES "mcp_oauth_clients"("client_id") ON DELETE CASCADE ON UPDATE CASCADE
);
CREATE INDEX "ix_mcp_oauth_refresh_grant_live" ON "mcp_oauth_refresh_credentials"("grant_id", "revoked_at", "expires_at");

INSERT INTO public._prisma_migrations
  (id, checksum, finished_at, migration_name, logs, started_at, applied_steps_count)
VALUES
  (gen_random_uuid()::text, current_setting('growdesk.mcp_oauth_checksum'), clock_timestamp(),
   '202610200027_mcp_oauth', NULL, transaction_timestamp(), 1);
\endif

DO $mcp_oauth_runtime_grants$
DECLARE
  app_role text := current_setting('growdesk.mcp_oauth_app_role');
BEGIN
  EXECUTE format(
    'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.mcp_oauth_clients, public.mcp_oauth_authorization_codes, public.mcp_oauth_grants, public.mcp_oauth_refresh_credentials TO %I',
    app_role
  );
END
$mcp_oauth_runtime_grants$;

COMMIT;
