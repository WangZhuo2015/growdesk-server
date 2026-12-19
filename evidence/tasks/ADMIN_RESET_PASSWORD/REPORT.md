# Family administrator password reset

IMPLEMENTED_NOT_REVIEWED · 2026-12-19 · `codex/admin-reset-password-20261219` · clean starting point `f8d685f8b373d8e337532ddb2f7c678a4a616855`

## Frontend contract

Send `POST /api/v1/auth/password/admin-reset` (operation `adminResetPassword`) with a Bearer access token and JSON. Both fields are required.

| Field | Meaning |
| --- | --- |
| `targetUserId` | UUID of the user from the family member list. Use the user ID, distinct from the membership ID. |
| `newPassword` | String of 8–100 characters, matching change and recovery. Confirm locally before submission. Existing bcrypt compatibility uses the first 72 UTF-8 bytes. |

The only HTTP 200 payload is `{"data":{"success":true}}`. Errors use `error.code`, `error.message` and `error.requestId`.

| HTTP | Code | Meaning |
| --- | --- | --- |
| 400 | FST_ERR_VALIDATION | Request failed schema validation. |
| 400 | BAD_REQUEST | Self-reset. Direct the caller to `changePassword`. |
| 401 | UNAUTHORIZED, SESSION_REVOKED, SESSION_NOT_FOUND, USER_NOT_FOUND | Missing/invalid token or caller session/account no longer active. |
| 403 | FORBIDDEN, FAMILY_ACCESS_DENIED | Caller lacks shared-family admin rights or lost family access during the request. |
| 404 | RECORD_NOT_FOUND | Unknown, deleted or outside the caller's active families. |

## Authorization and transaction

Go matches the embedded OpenAPI operation and validates input before authentication. Registering with public=false makes ServeHTTP populate Principal from the verified JWT and live device session. getCurrentUser (me) returns userDTO only. Family administration uses familyRole and requireAdmin, independent of baby_members. The server chooses a live shared family, preferring one administered by the caller, locks its sync row and rechecks both active memberships. No client-supplied role, family or caller ID participates.

A shared family admin can reset any other active member, including another admin. The password and session changes apply to the whole account across all families. This matters if multi-family usage expands. The server locks the target sync row in the same order as login, verifies the live target and caller session, hashes at cost 12 and commits the password update, version increment, rehash flag reset, timestamp, all outstanding device and refresh revocations and one cursor increment together. Hashing holds the family lock briefly. Admin reset has no recovery-code batch to consume. Existing recovery codes remain intact.

## Diff and evidence

- `internal/backend/auth.go` registers the protected handler and shares the credential update with recovery.
- `packages/contracts/src/auth.ts`, `packages/contracts/src/routes.ts`, `contracts/openapi.json` define the schema, route and generated snapshot. The SH03 tag follows sibling auth routes. This task targets the Go runtime.
- `internal/backend/foundation_test.go` updates the operation count. `internal/backend/admin_reset_password_integration_test.go` exercises HTTP routing, anonymous and role denials, cross-family isolation, self-reset, unknown/deleted targets, length bounds, two devices and refresh credentials, version/cursor/cost, caller continuity, old and new logins.

All checks below exited 0. The Go package ran against an ephemeral PostgreSQL 16 cluster on loopback port 52489, database and non-superuser owner `test_reset`, after applying all tracked Prisma and native SQL migrations. The harness received TEST_PASSPORT_DATABASE_URL and PASSPORT_REQUIRE_INTEGRATION=1 in an isolated environment. The cluster was stopped after testing.

- `npm run --workspace=@growdesk/contracts build`
- `npm run backend:contracts:generate`
- `npm run backend:contracts:check` — 114 paths and 163 operations
- `go test -count=1 ./internal/backend` — passed in 14.067s
- `go vet ./...`
- `go build ./...`
- `git diff --check`

Independent review and frontend integration remain open. No production access, service changes, merge or deployment. The requested parent-directory report location falls outside the allowed workspace, so this evidence file is the report.
