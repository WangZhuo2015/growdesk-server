# MCP_USAGE_PAGE_20261020

Implementation status: **IMPLEMENTED_NOT_REVIEWED**. This report does not claim formal ACCEPTED status. Independent scoped source review is recorded in `review.md`; runtime deployment is recorded separately below.

## Scope and cause

User reported that the 已连接 AI page would not open. The existing shared-backend branch of legacy Web `app/api/mcp/usage/route.ts` returned `babyInfo`, while `AiUsageDashboard.tsx` dereferenced `data.baby.nickname`. A successful authenticated fetch therefore caused a React render exception.

The route now uses the existing `McpUsageDashboardData` type and returns `baby: {id,nickname,familyId,familyName}`. No baby returns an actionable 400 instead of synthesizing an empty ID or a real baby nickname. `BridgeError` preserves API validation, tenant-denial, session and outage statuses. Existing legacy-mode aggregation is unchanged. No backend schema, migrations, grants or business data were changed in this repair.

## Verification

- Narrow Next production webpack build and TypeScript validation passed. Build ID: `euYp6iTn1IJn1CXjI4Toy`.
- Detached artifact tested against an owned PG18/Redis8/Go stack with test_ users/families/babies and fake provider keys. The installed libsql ARM64 optional binding is explicitly included in the standalone artifact.
- 10 MCP/OAuth unit tests and 16 real cross-runtime integration groups passed. Added checks cover authenticated requested/default baby DTOs, anonymous/MCP-bearer rejection, invalid/missing baby IDs, and an actual second tenant baby. No production service or database was used for these tests.
- Chromium 153.0.8010.12 rendered the real dashboard with the actual authenticated API response and refreshed without page errors. No API response was mocked. The browser header forwards a real owned BFF login session because a production Secure __Host cookie cannot be stored over this owned HTTP listener; browser HTTPS cookie storage is outside this check. Asset requests are rewritten to the real standalone static files as nginx does; all external origins are blocked.
- Three early test failures are retained: an invalid-format ID correctly returned 400 rather than the test's expected 404; installed Chromium revision differed from Playwright's default; Secure __Host cookie insertion over HTTP was rejected. The runner/expectations were fixed, with no product behavior weakened. Final `owned-integration.json` is PASS.

## Runtime deployment and checks

Only `growdesk-mcp-web.service` was updated with the detached Web artifact, and one exact nginx route `/api/mcp/usage` was added to the existing dedicated MCP fragment. Main Web, main Go, notification worker and MCP Go PIDs were unchanged. The main page and modal continue to use their existing UI; the repaired response now matches that UI. The artifact also includes the existing AI usage page for isolated browser verification; nginx continues routing that public page to the main Web.

Existing source/version differences still prevent replacing the whole main app from this checkout; the dedicated service avoids doing so. The previous standalone artifact and nginx fragment are retained for rollback. Previous hashed OAuth assets are retained for already-open authorization tabs. No environment file or production secret values were read. No production test account or record was created.

`deployment.json` records deployment facts and unchanged service PIDs. `public-smoke.json` records 13 anonymous read-only public checks, including homepage/page 200, usage unauthenticated 401, MCP 401, discovery 200, and OAuth static assets 200. Production authenticated account behavior was not exercised; authenticated rendering was verified only in the owned stack.

Rollback: restore `/home/ubuntu/growdesk/mcp-releases/20261020/nginx-mcp.before-usage-20261020.conf` to its fragment after checking for intervening edits; validate the singbox nginx config and HUP its verified master. Stop only the MCP Web service, exchange its standalone directory with `web/standalone-before-usage-20261020`, then start that service. This rollback makes the usage request hit its previous main-Web implementation again.

## Known remaining functionality

This fixes page rendering only. The existing shared-backend branch still returns empty connection/audit lists and placeholder counters, including successRate 100. They do not describe actual OAuth grant state or real usage. The new backend has durable OAuth grants but no connections management endpoint or call-level audit aggregation; this work does not fabricate or reconstruct missing history. `familyName` is also still the existing generic label. These functional gaps are explicitly distinct from the repaired render failure.

## Changes

- Legacy Web: `app/api/mcp/usage/route.ts` (single product source file; exact diff in `web-usage-route.patch`).
- Server evidence/test tooling: optional `--usage-dashboard` coverage in `scripts/go-web-mcp-integration.py`, and `scripts/test-mcp-usage-browser.cjs`. Existing LLM/MCP worktree changes were preserved. No commit or push was performed.
