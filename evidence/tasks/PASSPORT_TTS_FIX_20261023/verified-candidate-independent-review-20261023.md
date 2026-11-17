# Verified Passport candidate independent review

Date: 2026-10-23

Candidate: `/tmp/growdesk-passport-hotfix-0dwon0h6`  
Build: `/tmp/growdesk-passport-hotfix-0dwon0h6-build/growdesk-api`  
Binary SHA-256: `bf1684a189afba2dbb0fe2fbc418e144a7c6a2f154805210ac0f54658daca68e`

Review result: **PASS; 0 P1 findings, 0 P2 findings** for the reviewed Passport connection, request-correlation, TTS diagnostic and renderer overlay. The candidate remains un-deployed; implementation status remains `IMPLEMENTED_NOT_REVIEWED`.

## Source and test boundary

The candidate contains all 200 source inputs from the public release manifest, plus 12 hash-checked overlay files. Five overlays replace files in the baseline; seven add new files. The resulting tree has exactly 207 files, no extra paths, no symlinks, and no hash mismatch. The recovered notification source files match the release manifest. Source provenance is recorded in `github-source-recovery-20261023.md`; `source-baseline.json` is the exact 200-path/hash gate input and `overlay-manifest.json` records the 12 overlay hashes.

The candidate was built offline with cached Go 1.27.0 for linux/arm64. `go test ./...` recorded 444 pass events, 17 skips, and 0 failures. The four Passport database-dependent suites that skipped in that isolated full-suite run were then run against an owned PostgreSQL 18 / Redis 8 stack with the candidate's 25 Prisma and 4 native migrations. All four top-level suites and all 25 subtests passed without skips or failures. The test database used a unique `test_` role/database, loopback-only non-default port, matching owner role, and non-superuser privileges; the environment and containers were cleaned up.

The exact connection/request-ID/stream diagnostic race run recorded 28 pass events, 0 skips, and 0 failures across 13 top-level tests. Existing local TTS acceptance evidence records real installed Sherpa/ffmpeg PCM generation, cancellation cleanup, and pipeline-stage logging; those slow local acceptance checks were not duplicated here. The remaining 6 voice-context database suites and 7 opt-in local TTS tests were not part of the requested rerun, so the full-suite skip count remains 17.

## Review findings

- Authentication expiry records a fixed local reason and cancels the session before waiting for the serialized close write. The writer releases its mutex before invoking failure handling; JSON, audio, Ping/Pong, and close control writes share the same mutex and bounded write deadline.
- Server Ping runs every 20 seconds. Pong and ordinary incoming frames refresh a two-minute read deadline. The race tests cover both activity paths and expiry while a writer is blocked.
- Peer close text cannot forge a local `token_expired` cause. Peer close codes remain numeric, and log reasons are fixed classifications.
- Request IDs are server-generated. A proxy `X-Request-ID` is retained only when it is exactly 32 hexadecimal characters. A random 128-bit connection ID correlates open/close, speech outcome and local TTS stage events.
- Logs contain only fixed stage/provider/code values, request/connection IDs, timing and byte counts. They omit URI/query, addresses, authentication headers, transcripts, reply text, raw provider/process errors and PCM.
- Local TTS stage success is `PROCESS_EXITED`, not PCM validation. The overall TTS path separately validates WAV/PCM and records final send outcome. The renderer overlay only changes Sherpa to four CPU threads; fixed root-owned paths, local-only assets, bounded input/output, finite audio checks and partial-output rejection remain intact.

No P1/P2 defect was found in the reviewed scope. Long-response latency, production-scale concurrency and actual older-device reconnection compatibility remain unmeasured. This review does not authorize deployment and does not change the source implementation status.
