# Medication administrations

Status is IMPLEMENTED_NOT_REVIEWED on the GrowDesk worktree based on b441ace. The implementation was deployed on 2026-11-24.

The Go care service now persists medication name, administered amount, unit, timestamp, notes and recorder. It exposes five operations under the baby-scoped medication-records route. The MCP bridge permits list and create, verifies the grant and stamps the recorder and source. Versioned corrections and soft deletion update the family change stream and timeline in the same transaction as the record.

## Verification

- The full internal/backend Go test package passed. The generated OpenAPI matched the contract source with 120 paths and 172 operations.
- An isolated Go API with disposable PostgreSQL 17 and Redis 8 applied the new migration. Test caregivers exercised PKCE issuance, MCP read/write permissions, cross-family denial, duplicate writes, date boundaries, stale edits/deletes and delayed replay after deletion.
- In a separate end-to-end run, a loopback Next server using the Go adapter published both medication MCP tools. The test created an administration through HTTP MCP, retried with a new JSON-RPC request ID, saw one row through the panel API, corrected its amount in the panel, read that correction through MCP and verified deletion from both views.
- The Baby Panel Chromium flow passed on a 390px viewport with a browser timezone of America/Los_Angeles. It exercised Beijing-time display, zero-amount validation, history filtering, timeline navigation, corrections and deletion.

## Production rollout on 2026-11-24

The live growdesk PostgreSQL database was backed up with pg_dump before applying migration 202611240029_medication_records. The archive checksum and table of contents were verified. The migration and Prisma journal entry committed atomically. The new table had zero rows after migration and both foreign keys were present.

The published Next.js 16.4.6 build is 8Pq0RQN3pqvW0N_RKNMab. The standalone build passed an isolated PostgreSQL round trip before deployment. The baby-panel and growdesk-mcp-web services serve this build. The growdesk-mcp-api service runs b441ace+gpt-effort-medication-20261124. The primary voice-capable Go service remains on port 3081. The main Web launcher directs medication, timeline and OAuth MCP domain requests to the Go service on 3092.

The public medication page returned HTTP 200 with the published build ID. Anonymous medication and MCP requests returned HTTP 401, and the protected-resource metadata identified the canonical MCP URL. Production verification used read-only requests.

The release files are under /home/ubuntu/growdesk/medication-releases/20261124-01. Each of the three updated services has a release-specific systemd drop-in named zzzzzzzzzzzzzzzzzzzzzz-medication-20261124.conf. Disabling those drop-ins and restarting the services restores the preceding binaries and Web artifacts. The additive database table may remain in place during an application rollback.
