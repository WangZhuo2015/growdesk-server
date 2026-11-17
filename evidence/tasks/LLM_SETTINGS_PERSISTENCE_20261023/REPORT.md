# LLM settings persistence verification

Status: **verification completed; source remains `IMPLEMENTED_NOT_REVIEWED`**. This task adds only the migration-specific admin wrapper and its isolated PostgreSQL test; it does not change an API/runtime module. Nothing was committed or deployed.

## Interface conclusion

The current root source has authenticated Go and TypeScript `GET/PUT /api/v1/web/ai/preferences` routes backed by PostgreSQL. The `(user_id, feature)` key gives each user an independent selection per feature. The contract includes `chat`, `daily_summary`, `tips`, `voice`, `growth_ocr`, and `medical_ocr`, among other AI features. The Go route is registered, and request validation rejects owner, credential, endpoint, and other extra fields. This completes the backend persistence interface for independent choices. It does not establish whether the settings UI lets users choose a model before GPT loads; that is frontend behavior and was outside this backend verification.

The API candidate at `/tmp/growdesk-mcp-candidate-20261020` has no preferences route, model, or `202610200026_llm_preferences` migration. It already has the MCP OAuth route assembly and the `202610200027_mcp_oauth` migration, so the preferences contract should be added as an incremental hunk and migration 026 should remain ordered before 027.

## Verification

`scripts/go-llm-preferences-integration.py` builds the current root Go API and runs it against a disposable owned PostgreSQL 18 and Redis 8 pair. The command used an `env -i` allowlist, cached Go 1.27, and `GOPROXY=off`. The runner imports the existing `scripts/go-integration.py` ownership setup; its generated database, role, JWT key, Redis password, ports, and test accounts are temporary. It does not read `.env`, production secrets, or `llm-profiles.json`; it makes no LLM/provider calls.

The test used two `test_` identities, each registering its own test family. It covered anonymous rejection; concurrent writes and reads for `chat`, `daily_summary`, `tips`, `voice`, and `medical_ocr` with distinct test-only source/profile/model selections; user isolation; rejection of forged `userId`/`ownerUserId`, provider key/base URL/header fields, and an MCP-audience token. The first Go OS process was stopped with SIGTERM and exited cleanly. A fresh Go process connected to the same isolated database and read back both users' selections. The runner confirmed that no owned containers remained after cleanup, which discarded the test tenant. Sanitized output is in [integration.log](integration.log).

The existing `LLM_FEATURE_PREFERENCES` report records a full migration-to-Prisma schema diff exit 2 with 33 changed tables, and the normalized diff matched the pre-task HEAD. This run replayed the migrations into a fresh owned database; it did not alter an old migration or bypass the known drift.

## Candidate incremental file set

For persistence and contract parity in the 3092 candidate, merge only the preference-specific hunks/files below, retaining its existing MCP OAuth changes:

- Go route: add `internal/backend/llm_preferences.go`; add `registerLlmPreferences()` in `internal/backend/register.go`; add the strict extra-field check in `internal/backend/contract.go`.
- Contract: add `packages/contracts/src/llm-preferences.ts`; add its import/spread to the existing `packages/contracts/src/all-routes.ts` and export to `packages/contracts/src/index.ts`; regenerate `contracts/openapi.json` from the merged contract source.
- Persistence/lifecycle: add the `LlmPreference` model and `User.llmPreferences` relation in `prisma/schema.prisma`; add `prisma/migrations/202610200026_llm_preferences/migration.sql` before existing migration 027; add the soft-delete cleanup hunk to `internal/backend/auth.go`; include selections in `internal/backend/native_exports.go` user export.
- TypeScript parity: add `apps/api/src/routes/llm-preferences-routes.ts` and `apps/api/src/services/llm-preferences-service.ts`; register the route in the existing `apps/api/src/app.ts`.
- Tests: add `tests/integration/llm-preferences.test.ts` and adapt/use `scripts/go-llm-preferences-integration.py` for a genuine Go process restart.

Do not copy the root `all-routes.ts`, `index.ts`, `schema.prisma`, or contract-generator file wholesale: the candidate already contains MCP OAuth/MCP bridge declarations, and the root diffs in those files include unrelated MCP/model-info hunks. The incremental merge should preserve those candidate versions and add only the preferences entries.

## Migration 026 admin wrapper

Added `deploy/llm-preferences-admin-migrate.sql` for only `202610200026_llm_preferences`. It requires `current_user=postgres`, an explicitly matching target database, a present non-superuser runtime role, trusted `public` schema ownership, the expected Prisma journal shape, and the existing `users(id)` primary key. The source migration's raw-byte SHA-256 is pinned as `22e0ecd5a041cd9c5dd668ad2e43aff2e17f3862adc3855e59ebed55d00f50af`; the wrapper creates only `llm_preferences`, records one migration journal row in the same transaction, and grants the runtime role only `SELECT/INSERT/UPDATE/DELETE` on that table. It rejects mismatched or partial journal/table state and does not alter schema ACLs.

`python3 scripts/test-llm-preferences-admin-migrate.py` passed against the existing disposable PostgreSQL 18 ownership harness. The script verifies the raw source checksum, first apply, exact journal row, direct app-role ACL and no `PUBLIC` grants, repeat idempotency, wrong target database, superuser and missing app roles, wrong checksum, successful journal with a missing table, orphan table refusal without mutation, and rollback after a real mid-DDL primary-key-index collision. It also confirms the wrapper leaves the `public` schema ACL unchanged. The harness strips inherited DB/config environment variables and creates/removes its own labeled test containers; no production configuration or data was read or contacted.

These are implementation and isolated migration-test results only. The wrapper and migration have not been independently reviewed or applied to a deployed database.
