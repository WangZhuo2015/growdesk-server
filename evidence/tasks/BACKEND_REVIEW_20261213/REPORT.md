# Backend review · 2026-12-13

**IMPLEMENTED_NOT_REVIEWED** · Verified locally on 2026-12-12 UTC. Branch `codex/review-improve-20261213` at `b441ace5883613caba1719764234ebf57121a6a1`. All edits are uncommitted.

The ranked report and scoped diff are in `~/codex-review-20261213/backend-findings.md` and `~/codex-review-20261213/backend-fixes.patch`. The patch excludes the user's pre-existing changes. It contains 12 edited source files and two new regression test files under `internal/backend/`.

| Changes | Files |
| --- | --- |
| Uploader-only AI inputs, including legacy resolution and snapshot/export metadata | `attachments.go`, `legacy_attachment.go`, `web_ai_sessions.go`, `native_snapshot_catalogs.go` |
| Device-specific Passport history, live access checks, bounded voice work, exact action confirmation and HTTP limits | `passport_ws.go`, `passport_cards.go`, `server.go` |
| Generic push copy, permission-bound cursors, filtered pages, private snapshot status and medication projection | `native_push.go`, `sync_feed.go`, `native_snapshots.go` |
| MCP refresh audience and default dose validation | `mcp_oauth_store.go`, `mcp_oauth.go` |
| Regression and integration tests | `review_boundaries_test.go`, `review_boundaries_integration_test.go` |

## Verification

Go 1.27.0 ran offline with a clean environment. Each database run created a new PostgreSQL 16 cluster on loopback, verified the instance, a dedicated non-superuser role and its owned test database, applied 30 Prisma and 3 native migrations, and required integration tests via `PASSPORT_REQUIRE_INTEGRATION=1`. The tests used isolated test users, families and babies. The WebSocket test used synthetic speech and AI responses. The cluster was stopped and removed after each run.

- `go test ./...` passed in 19.3 s with exit 0.
- `go test -race -count=1 ./...` passed in 122.3 s with exit 0.
- `go vet ./...`, `go build ./...` and `git diff --check` each returned 0.
- A targeted race run originally failed on fixture SQLSTATE 42P08. Explicit text casts fixed the parameter mismatch. Both the focused and full reruns passed.

## Independent review needed

Verify the one-time 410 reset for old family cursors and recovery without a registered snapshot page endpoint. Check Passport device isolation, expiry, revocation and firmware support for `actionIds`. Review existing snapshot/export retention. Remaining P1 work covers push account binding, BFF revocation, account deletion, supplement events, snapshot download and shared limits. The sibling Web check was source-only. No production systems, migration of existing data, external providers or real pushes were involved.
