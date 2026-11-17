# MCP OAuth migration helper evidence — 2026-10-20

Status: `IMPLEMENTED_NOT_REVIEWED`. This is operational preparation only: no production environment was read, no production database was contacted, and no deployment or live migration was performed.

## Change

Added `scripts/mcp-oauth-migrate.mjs` to apply only `202610200027_mcp_oauth/migration.sql`. It requires the explicit `--apply` mode and an explicit PostgreSQL `DATABASE_URL`; it does not load dotenv files or invoke `prisma migrate deploy`. `--check` verifies the checked-in SQL and SHA-256 without connecting to a database.

Apply is one PostgreSQL transaction under a migration-specific advisory lock. Preflight requires a trusted `public` schema, a compatible `public._prisma_migrations` table owned by the current migration role, and the public base tables/unique keys referenced by migration 27. The script refuses partial MCP table sets, any MCP table without a matching successful journal row, mismatched checksums, unresolved migration rows, and journal/table disagreement. A matching completed journal row is skipped only if all four MCP tables and the expected validated foreign keys/targets are present. Migration DDL and its Prisma journal row commit or roll back together.

## Validation

`python3 scripts/test-mcp-oauth-migrate.py` passed against the repository `OwnedEnvironment`: a disposable PostgreSQL 18 container, random non-superuser `test_go_*` role/database, and cleanup limited to containers labeled with that run's owner token. The harness applied migrations 001–027 to the isolated database, removed only its four MCP OAuth tables, and created an empty Prisma journal before exercising the helper.

Observed checks:

- First apply succeeded and recorded the exact SQL SHA-256 (`a041112a8078635050e70d0b61ac1b0d0d300b23589f8dabca1e398b88516af9`) with one Prisma migration step.
- Repeated apply skipped without inserting a duplicate journal row.
- A mismatched journal checksum was rejected.
- A matching journal with one MCP table missing was rejected.
- An induced index-name collision failed after table creation began; the transaction left no MCP tables and no journal row.
- An MCP relation with no matching journal was rejected without changing it.

Also passed `node --check scripts/mcp-oauth-migrate.mjs`, `node scripts/mcp-oauth-migrate.mjs --check`, and `python3 -m py_compile scripts/test-mcp-oauth-migrate.py`. No wider migration or application suite was run.
