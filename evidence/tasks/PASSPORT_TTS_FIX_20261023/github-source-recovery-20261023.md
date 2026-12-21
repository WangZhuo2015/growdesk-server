# Passport production source recovery

Date: 2026-10-23

The fetched remote branch `origin/codex/server-local-changes-20261022` contains commit `b5aecc5f0b9d934148dee38da659da6e6e85e17c` (`feat: save Passport voice and family notification changes`), whose parent is `516371a5959e11db865969cd0b2f9aa42be9bfa2` (`origin/main`). The reported runtime revision `ba7abcfb0ffe7253b8bff9322c15ab620a5743a8` is not present in the fetched repository object database or remote refs. However, the two missing source files are present at the remote commit with content matching the deployed source manifest exactly.

| Source path | Git blob | SHA-256 from commit | Manifest SHA-256 |
| --- | --- | --- | --- |
| `internal/backend/family_notification_content.go` | `363a155b6737d23adb92a89401310e638627cdda` | `5827e4dd05cef86c106ac6264dd1d4d6a2b443ca0bf6fa20d07e72cc923de32c` | `5827e4dd05cef86c106ac6264dd1d4d6a2b443ca0bf6fa20d07e72cc923de32c` |
| `internal/backend/family_notification_content_test.go` | `849485066bd4c4ff27ab3c1d29ece0850fc69512` | `bca77ba27917e0f5be438a04afb027556c60bf11ec02a3e52f73af65a0c321b5` | `bca77ba27917e0f5be438a04afb027556c60bf11ec02a3e52f73af65a0c321b5` |

The public release manifest at `/home/ubuntu/growdesk/push-releases/readable-notification-copy-20261007/server/bundle-manifest.json` declares revision `ba7abcfb0ffe7253b8bff9322c15ab620a5743a8`, baseline revision `8b9edd3be223c2e784bf3ba617d7f11eac27323a8`, and 200 source inputs. Its 200 path/hash entries exactly equal the existing Passport gate manifest in `source-baseline.json`. A direct SHA-256 comparison of every manifest input against commit `b5aecc5` found 200 matches, zero missing paths, and zero mismatches. This supersedes the earlier gate result that only 198 inputs matched the retained October 6 snapshot.

The branch was fast-forward merged from `516371a` to `b5aecc5` in the clean isolated worktree `/tmp/growdesk-passport-recovery-20261023`, branch `codex/passport-recovery-20261023`. No branch source changes were applied to the dirty root worktree; only this requested evidence report was added there. Nothing was pushed or deployed. The remote commit changes 530 paths. Compared with the root worktree's dirty paths at verification time, nine paths overlap: `contracts/openapi.json`, `internal/backend/ai_provider.go`, `internal/backend/ai_run_commands.go`, `internal/backend/foundation_test.go`, `internal/backend/native_media.go`, `internal/backend/native_processors.go`, `internal/backend/passport_ws.go`, `internal/backend/server.go`, and `packages/contracts/src/routes.ts`.

A name-only scan of the 530 changed paths found no `.env`, credential or key/certificate names, database payload extensions, or user-data storage paths. The commit tree has 1,148 entries and no Git symlinks. This was a path-name and Git-mode audit; no environment files, database contents, or user content were opened.

The existing gate `scripts/stage-passport-hotfix.py` was run with the isolated merged worktree as baseline. It staged a review-only source candidate at `/tmp/growdesk-passport-hotfix-0dwon0h6`, verifying all 200 baseline inputs and applying 12 hash-checked overlay files. The candidate contains the expected union of 207 unique files, with no extra paths, symlinks, or hash mismatches; the two recovered notification files retain the exact manifest SHA-256 values above. The gate reported `deployed: false`. No build or tests were run against this newly restaged candidate, so it remains pending review and validation.

## Follow-up: exact candidate build and tests

The previous paragraph records the state when the source recovery gate was first run. Subsequent validation completed against that exact staged candidate. An independent tree audit confirmed 200 baseline input hashes, 12 overlay hashes (5 replacements and 7 additions), the exact 207-file union, and no symlinks, extra paths, or hash mismatches. The candidate built offline with cached Go 1.27.0 for linux/arm64; its binary SHA-256 is `bf1684a189afba2dbb0fe2fbc418e144a7c6a2f154805210ac0f54658daca68e`.

The complete Go suite recorded 444 pass, 17 skip, and 0 fail events. The four Passport database suites were separately run against owned PostgreSQL 18 / Redis 8 with the candidate's tracked migrations; all four suites and 25 subtests passed, with no skips or failures. The targeted connection/request-ID/stream race run recorded 28 pass events, with no skips or failures. Exact build, test, and review receipts are in `verified-candidate-build-20261023.json`. This update does not indicate deployment: the candidate remains uninstalled and the task status remains `IMPLEMENTED_NOT_REVIEWED`.
