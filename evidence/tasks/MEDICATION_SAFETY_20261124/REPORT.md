# Medication administration safety

Status `IMPLEMENTED_NOT_REVIEWED`.

The Go medication endpoint checks the active ledger for the authorized baby's records within 24 hours on either side of the proposed administration. It performs this check while holding the existing family mutation lock and before writing the record, timeline, sync change, or receipt. A conflicting request returns `MEDICATION_SAFETY_CONFIRMATION_REQUIRED` with the warning details. Edits exclude the record being edited. Successfully completed matching requests replay before a renewed safety check.

The optional caregiver-verified weight and acknowledgement are request values. They are excluded from persisted ledger data and the idempotency hash. The successful write response may include the evaluation; subsequent reads return the ledger record. The embedded catalog mirrors the Baby Panel catalog.

## Verification

- The canonical OpenAPI check passed for 120 paths and 172 operations.
- The Go boundary tests passed and match the four Baby Panel cases for product form, spacing, rolling day, and ingredient uncertainty.
- The isolated native HTTP regression passed on PostgreSQL 17.11 and Redis 8 with Go 1.27.0 and 1.27.1 builds.
- The integration test verified that only one of two concurrent requests could record a close administration without confirmation. It also verified an edit, backfill, confirmed write, idempotent replay, and matching medication and timeline counts.
- The SQLite REST and MCP tests passed in an independent working copy on port 3097. The test runner cleaned up its accounts and service.
- The build was delivered for further testing without applying production changes.

Run the Go HTTP regression using `python3 scripts/go-medication-safety-integration.py --binary <go-api-binary> --postgres-image postgres:17.11-bookworm`. It starts and cleans up only the database and cache containers it owns.
