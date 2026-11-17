# Passport TTS Hotfix Independent Review

Date: 2026-10-23  
TTS review status: **PASS — renderer and redacted Passport Nginx access log**

## Review scope

Reviewed the exact installer, renderer, and log-format files:

- `deploy/passport-tts-hotfix.py`
- `evidence/tasks/PASSPORT_TTS_FIX_20261023/synthesize.py`
- `deploy/nginx/growdesk-passport-log-format.conf`

The Go connection/TTS-stage candidate is reviewed separately below. Its review does not establish complete-source provenance or deployment readiness.

## Hash and behavior checks

The installer's default read-only `plan` completed successfully and verified these reviewed values:

| Target | Before SHA-256 | Planned SHA-256 |
|---|---|---|
| TTS renderer | `2d9431ff06a61ebf85eb4d85ab9cf3a44b656341895a22fe6cf307e6c7fa62a5` | `dbe56d3094a9ef2e1334e59e8af0a2e5270dea30d67e49e1ac29936226027a65` |
| Passport Nginx config | `7ca77ec2dbc61521cd8042ab2aaa50952f0fd6f88f5717c9b42cbb5df3bce7e8` | `71b2b5a8c605653fc98b0c6e9aefe5ee9ae50d588a997046659ee5c05a03c1da` |
| Nginx log format | — | `fa1e9c02ddf2350ce5ad30135dae0cdcdfaebe6ca7eec6ac7463d856a4f4039d` |
| Main API binary | — | `f0bf9f85bc7e347a2aca6024bbbc846bdbe9d43c5cb710e9092e2a466c802462` |

The plan reported `mainApiReplacement: false` and `apiRestartRequired: false`. The renderer change is exactly the reviewed `num_threads=1` to `num_threads=4` transformation; its fixed model paths, bounded input/output, finite PCM checks, and interrupted-generation rejection remain in place. The JSON access log contains ten approved timing/status/byte fields and excludes request URI/query, addresses, headers, device identity, transcript, and reply.

## Recovery and deployment evidence

The operator reports five isolated root-owned `/run` tests passed with a real temporary Nginx process and real atomic file writes: apply plus rollback preserves the API hash; hard interruption after the renderer write recovers from the prepared receipt; rollback refuses an unknown concurrent config edit; an unreviewed log format is rejected; and a symlink state parent is rejected. The test source is `scripts/test-passport-tts-hotfix.py`; the reviewer did not rerun it.

The operator also reports the reviewed renderer and log change was applied, the main API PID/start/hash remained unchanged, and `nginx -t` passed. The reviewer ran only the default read-only `plan`; no `--apply` or production mutation was performed during this review.

## Go candidate review

Review status: **PASS — reviewed candidate logic and recorded isolated tests**  
Candidate: `/tmp/growdesk-passport-fix-20261023`  
Date: 2026-10-23

Reviewed the connection lifecycle and request correlation changes in `passport_connection.go`, `passport_connection_test.go`, `passport_ws.go`, `passport_voice_diagnostics.go`, `stream_diagnostics.go`, `passport_tts.go`, `passport_tts_local.go`, `passport_tts_stages.go`, and the TTS stage tests.

The P2 peer-close attribution issue is fixed. `safeWebSocketCloseReason` ignores peer-supplied text, and a peer's `1008/token_expired` close is recorded as `peer_close`; only the authenticated session's own expiry timer records local `token_expired`. The real WebSocket regression test covers forged peer text, while the local-expiry test still verifies the server's `1008/token_expired` response and local lifecycle cause. Cancellation is signaled before the close write and socket close, so an expiry does not wait for the serialized writer before canceling work. JSON, binary, and control writes share the connection writer mutex. Ping/Pong and received activity refresh the configured read deadline, preserving the two-minute connection read window. Close diagnostics retain the numeric code and use fixed safe reason classes rather than logging peer text. The validated proxy request ID appears in connection diagnostics, and the connection ID appears in connection and TTS-stage diagnostics for correlation.

The reviewer independently ran the targeted connection/request-diagnostic/TTS-stage tests with Go's race detector in an environment with no production credentials or database/API access; they passed. The recorded final connection-review run reports 28 passing cases with no skips or failures in `go-final-connection-review-tests.jsonl`. Separate operator evidence reports that installed local Sherpa/ffmpeg acceptance and the actual local-pipeline stage-diagnostics test passed; these were not rerun as part of this review.

## Decision boundary

The TTS PASS above applies to the renderer and redacted Nginx logging change. The Go PASS applies only to the named candidate snapshot and reviewed behavior. Exact-source provenance remains unresolved, so this is not a complete-source verification, release acceptance, deployment authorization, or claim that the Go candidate is installed. The TTS renderer/log deployment evidence does not change that boundary.

## Subsequent exact-source candidate review

The source gap described above was resolved later on 2026-10-23. Review and test evidence bound to the recovered 200-input/12-overlay candidate is recorded in [verified-candidate-independent-review-20261023.md](verified-candidate-independent-review-20261023.md) and [verified-candidate-build-20261023.json](verified-candidate-build-20261023.json). This follow-up does not mark the source implementation as accepted or deployed; its recorded status remains `IMPLEMENTED_NOT_REVIEWED` / `NOT_DEPLOYED`.
