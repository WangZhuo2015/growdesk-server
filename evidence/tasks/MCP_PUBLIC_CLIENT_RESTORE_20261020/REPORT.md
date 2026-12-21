# MCP legacy public client recovery

Status: **IMPLEMENTED_NOT_REVIEWED**

Added an operator-only CLI to restore a trusted legacy dynamic registration for a public OAuth client using its original `client_id`, exact HTTPS callback list, allowed scope set, and creation timestamp. The input schema is an exact field allowlist; the CLI rejects confidential auth methods, secret-bearing exports, non-dynamic clients, unknown scopes, and invalid callback URIs. There is no public client-adoption endpoint.

The database connection is assembled from explicit URL fields without passing the connection string to `pg`, so URL query overrides cannot replace the checked host, role, or database. Test mode requires the owned loopback PostgreSQL target, a non-default port, and `test_` database and role names. Production loopback mode requires an explicit `sslmode=disable`; remote production targets require `sslmode=require` or `verify-full` with certificate verification enabled. An omitted PostgreSQL port defaults to 5432.

The restore runs in a transaction with a per-client advisory lock. It reads only public registration metadata and whether `client_secret_hash` is null; it never selects the hash value. An absent row is inserted with the original ID and timestamp, an exact existing public row is a no-op, and any metadata or auth-method conflict rolls back without overwriting the row.

Validation passed against exclusively owned PostgreSQL 18 and Redis 8 containers using a synthetic client ID and callback. The Go API built successfully. The focused run covered target guards, pre-restore 404, rejection of unsafe source variants, concurrent one-insert/one-no-op recovery, exact persisted metadata with a null secret hash, non-overwriting conflicts, and S256 code exchange followed by MCP audience validation. Machine-readable results are in [OWNED_REPORT_GUARDED.json](OWNED_REPORT_GUARDED.json).

No production database, runtime secrets, real user data, or live service was accessed by this test. Production restore and deployment remain unperformed; independent review and the separate legacy-Web protocol run are pending.
