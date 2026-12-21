# Merge origin/main into codex/llm-feature-preferences

Status: IMPLEMENTED_NOT_REVIEWED

- Parents: d87d504d807811f34a60295440e344755c5bc9b9 and f8d685f8b373d8e337532ddb2f7c678a4a616855.
- Preserved vaccine ledger and MCP OAuth/bridge, including both 027 migrations. The migrations directory has 28 migration directories and migration_lock.toml (29 entries).
- Regenerated OpenAPI from the merged contract sources: 118 paths, 167 operations, 58 schemas. Removed duplicate AiModelInfo generator registration.
- Added a nested module marker to the tracked historical Passport source overlay so root Go package traversal does not compile that incomplete snapshot.
- Validation: `go build ./...` passed; `go test ./internal/backend -run 'TestContractInventory|TestMcp|TestVaccineLedger' -count=1` passed. Builds used local caches, no database or services.
- Limitation for follow-up: the MCP bridge does not forward the vaccine ledger representation header and does not allow updateVaccineRecord, so ledger-specific behavior is not fully accessible through the bridge. Vaccine atomic batches are also unsupported; they need transaction-aware implementation before enabling.
- This is an implementation report, not independent review, production migration, or deployment.
