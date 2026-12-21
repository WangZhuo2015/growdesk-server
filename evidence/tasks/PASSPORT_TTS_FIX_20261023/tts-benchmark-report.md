# Passport TTS candidate offline benchmark (corrected)

## Result

The candidate `deploy/tts/synthesize.py` rendered the fixed 167-byte `test_` Chinese response in 12.424–12.767 seconds across three sequential 4-thread runs. Each run produced a valid, non-silent 44.1 kHz mono S16 WAV and valid 24 kHz mono S16 PCM. This sample stays below the reported 20-second Go timeout with about 7.2 seconds of renderer-time margin before ffmpeg. This is a single short synthetic response, not a p95 or concurrent-load guarantee.

## Source fidelity and method

The tested 4-thread renderer is the exact candidate file at SHA-256 `dbe56d3094a9ef2e1334e59e8af0a2e5270dea30d67e49e1ac29936226027a65`. The 1- and 2-thread comparisons were generated from those exact bytes by replacing only the single `num_threads=4,` value; the harness verifies that reversing this substitution restores the original source. The 1-thread variant hashes to the installed renderer SHA-256 `2d9431ff06a61ebf85eb4d85ab9cf3a44b656341895a22fe6cf307e6c7fa62a5`.

The harness invokes the candidate process itself, so its directory ownership/mode checks, model configuration, `bounded_batch` output guard, inference, WAV encoding, and error handling all run in the measured path. The previous benchmark's hand-copied model worker omitted those checks and is superseded; its thread timings and audio peaks are not used here.

Runs were sequential on a host with four online CPUs. Each child had an 85-second soft / 89-second hard CPU limit, 90-second wall timeout, 4 GiB address-space limit, 16 MiB file-size limit, a private mode-0700 `/tmp` directory, and a minimal environment. TTS model assets were read-only and root-owned; the ASR check used its fixed local model. The fixed input was `test_宝宝刚刚喝了140毫升配方奶，我已经为你准备好记录。你可以按确认键保存，也可以继续告诉我实际喂奶时间或补充说明。` No production API, database, secrets, provider configuration, or external AI service was used.

## Measurements

`synthWallMs` covers launching the isolated Python renderer through complete WAV output. `ffmpegMs` is the subsequent conversion to the 24 kHz PCM format used by the stream. Synthesis and conversion are reported separately; their sums are approximately the full local render path.

| Threads | Run | Synthesis | WAV | WAV duration / peak | ffmpeg | PCM | PCM duration / peak |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 23.226 s | 898,092 B | 10.182 s / 16,598 | 89.0 ms | 488,734 B | 10.182 s / 16,614 |
| 2 | 1 | 14.813 s | 898,092 B | 10.182 s / 13,819 | 84.8 ms | 488,734 B | 10.182 s / 13,768 |
| 4 | 1 | 12.440 s | 898,092 B | 10.182 s / 12,988 | 88.5 ms | 488,734 B | 10.182 s / 12,987 |
| 4 | 2 | 12.767 s | 898,092 B | 10.182 s / 13,642 | 85.4 ms | 488,734 B | 10.182 s / 13,553 |
| 4 | 3 | 12.424 s | 898,092 B | 10.182 s / 15,578 | 85.7 ms | 488,734 B | 10.182 s / 15,571 |

All WAVs were mono, 16-bit, 44.1 kHz, and contained 439,472–439,993 nonzero samples. All PCM outputs were mono, 16-bit, 24 kHz, with 239,408–239,695 nonzero samples. Both formats were nonempty, within the renderer's 12 MiB WAV and 8 MiB PCM budgets, and had nonzero peak and RMS amplitude.

The 1-thread path plus ffmpeg took about 23.315 seconds, so it exceeds 20 seconds on this input. Two threads took about 14.898 seconds including ffmpeg. Four threads plus ffmpeg took about 12.510–12.853 seconds across the three runs. Four threads is the measured fastest setting here, but uses all four online CPUs; concurrent service requests may compete for CPU and were not tested.

## Offline intelligibility check

Before running ASR, the local wrapper and implementation were inspected and pinned by SHA-256: `/srv/asr/run.sh` `50c3a589…ab699c6`, `/srv/asr/sensevoice.py` `d0facc96…9bb22c4`. The wrapper only converts the provided local file with ffmpeg and invokes the local `sherpa_onnx.OfflineRecognizer` against its fixed on-disk model; it contains no network client or credential lookup. On the first 4-thread WAV, ASR exited successfully in 3.114 seconds and returned:

> ht宝宝刚刚喝了140毫升配方奶，我已经为你准备好记录，你可以按确认键保存，也可以继续告诉我实际喂奶时间后补充说明。

The recognized sentence is understandable, with a dropped synthetic `test_` prefix and a small wording difference near the ending. This is an intelligibility spot check, not an exact-transcription test.

## Minimal optimization direction

Changing the candidate from one to four model threads is enough to put this one response comfortably under 20 seconds in an isolated run. Before relying on it in service, bound simultaneous synthesis: this machine has four online CPUs, and the 4-thread renderer can consume all of them. Validate longer responses and concurrent calls under the same process limits. The candidate still starts a renderer process and initializes its model for each request; model reuse is a possible next latency reduction. Reducing first-audio delay requires sentence-level generation and chunk sending, because the current renderer returns a complete WAV before Go sends `tts.start`.

The benchmark harness now runs the source-derived renderer rather than a reimplemented model worker. Its JSON writer fails closed on malformed existing JSON; the self-check confirmed malformed bytes remain untouched. Results are stored mode `0600` in `tts-benchmark-candidate-results.json`; all private render and ASR temporary files were removed after each run.
