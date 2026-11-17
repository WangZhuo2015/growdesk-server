#!/usr/bin/env python3
"""Bounded offline benchmark of the exact candidate TTS renderer source.

Thread variants are derived from deploy/tts/synthesize.py by replacing only
its num_threads=4 setting. The 4-thread run executes that candidate file as-is.
No model implementation is copied into this harness.
"""
from __future__ import annotations

import argparse
import array
import datetime as dt
import hashlib
import io
import json
import math
import os
import pathlib
import resource
import signal
import stat
import subprocess
import sys
import tempfile
import time
import wave

ROOT = pathlib.Path(__file__).resolve().parents[1]
CANDIDATE = ROOT / "deploy/tts/synthesize.py"
EVIDENCE = ROOT / "evidence/tasks/PASSPORT_TTS_FIX_20261023/tts-benchmark-candidate-results.json"
PYTHON = pathlib.Path("/srv/growdesk-tts/venv/bin/python")
FFMPEG = pathlib.Path("/usr/bin/ffmpeg")
ASR_RUN = pathlib.Path("/srv/asr/run.sh")
ASR_SOURCE = pathlib.Path("/srv/asr/sensevoice.py")
EXPECTED_CANDIDATE_SHA256 = "dbe56d3094a9ef2e1334e59e8af0a2e5270dea30d67e49e1ac29936226027a65"
EXPECTED_ASR_RUN_SHA256 = "50c3a589c72bfa91a94075c64cac0a53a78768f3810162fc66b8ea155ab699c6"
EXPECTED_ASR_SOURCE_SHA256 = "d0facc9665aa87c0fed8bb845d46b210cb8a374708e218a189a59b19adbb22c4"
TEXT = (
    "test_宝宝刚刚喝了140毫升配方奶，我已经为你准备好记录。"
    "你可以按确认键保存，也可以继续告诉我实际喂奶时间或补充说明。"
)
TEXT_BYTES = TEXT.encode("utf-8")
MAX_WAVE_BYTES = 12 * 1024 * 1024
MAX_PCM_BYTES = 8 * 1024 * 1024
MAX_CPU_SECONDS = 89
WALL_TIMEOUT_SECONDS = 90
MEMORY_BYTES = 4 * 1024 * 1024 * 1024


class ChildTimedOut(Exception):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def minimal_environment(private_dir: str) -> dict[str, str]:
    # Deliberately do not inherit caller variables, credentials, or provider config.
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": private_dir,
        "TMPDIR": private_dir,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }


def apply_child_limits() -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (85, MAX_CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024 * 1024, 16 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))


def run_bounded(argv: list[str], *, input_bytes: bytes | None, cwd: str, timeout: int = WALL_TIMEOUT_SECONDS) -> tuple[int, bytes, bytes, float]:
    started = time.perf_counter()
    process = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=minimal_environment(cwd),
        start_new_session=True,
        preexec_fn=apply_child_limits,
    )
    try:
        stdout, stderr = process.communicate(input=input_bytes, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
        raise ChildTimedOut from None
    return process.returncode, stdout, stderr, (time.perf_counter() - started) * 1000


def pcm_stats(data: bytes, sample_rate: int) -> dict[str, int | float]:
    if not data or len(data) > MAX_PCM_BYTES or len(data) % 2:
        raise ValueError("PCM is empty, over budget, or has an odd byte count")
    samples = array.array("h")
    samples.frombytes(data)
    if sys.byteorder != "little":
        samples.byteswap()
    peak = max((abs(int(value)) for value in samples), default=0)
    nonzero = sum(value != 0 for value in samples)
    if peak <= 0 or nonzero == 0:
        raise ValueError("PCM contains only silence")
    rms = math.sqrt(sum(int(value) * int(value) for value in samples) / len(samples))
    return {
        "bytes": len(data),
        "durationMs": round(len(samples) * 1000 / sample_rate, 3),
        "peakAmplitude": peak,
        "rmsAmplitude": round(rms, 3),
        "nonzeroSamples": nonzero,
    }


def inspect_wave(data: bytes) -> dict[str, int | float]:
    if not data or len(data) > MAX_WAVE_BYTES:
        raise ValueError("WAV is empty or exceeds the candidate output budget")
    with wave.open(io.BytesIO(data), "rb") as reader:
        channels = reader.getnchannels()
        width = reader.getsampwidth()
        rate = reader.getframerate()
        frames = reader.getnframes()
        payload = reader.readframes(frames)
    if channels != 1 or width != 2 or rate != 44100 or frames <= 0:
        raise ValueError("WAV format differs from the candidate renderer contract")
    samples = array.array("h")
    samples.frombytes(payload)
    if sys.byteorder != "little":
        samples.byteswap()
    peak = max((abs(int(value)) for value in samples), default=0)
    nonzero = sum(value != 0 for value in samples)
    if peak <= 0 or nonzero == 0:
        raise ValueError("WAV contains only silence")
    return {
        "bytes": len(data),
        "channels": channels,
        "sampleWidthBytes": width,
        "sampleRate": rate,
        "frameCount": frames,
        "durationMs": round(frames * 1000 / rate, 3),
        "peakAmplitude": peak,
        "nonzeroSamples": nonzero,
    }


def convert_to_pcm(wav_bytes: bytes, private_dir: str) -> tuple[bytes, float, dict[str, int | float]]:
    wav_path = pathlib.Path(private_dir) / "test_candidate.wav"
    wav_path.write_bytes(wav_bytes)
    wav_path.chmod(0o600)
    argv = [
        str(FFMPEG), "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "1",
        "-filter_threads", "1", "-i", str(wav_path), "-map_metadata", "-1",
        "-threads", "1", "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "24000",
        "-ac", "1", "pipe:1",
    ]
    code, pcm, stderr, elapsed_ms = run_bounded(argv, input_bytes=None, cwd=private_dir, timeout=60)
    if code != 0:
        raise ValueError(f"ffmpeg failed with exit {code}: {stderr[:200].decode('utf-8', 'replace')}")
    return pcm, elapsed_ms, pcm_stats(pcm, 24000)


def ensure_asr_is_the_reviewed_offline_wrapper() -> dict[str, str]:
    run_bytes = ASR_RUN.read_bytes()
    source_bytes = ASR_SOURCE.read_bytes()
    hashes = {"runShSha256": sha256(run_bytes), "sensevoicePySha256": sha256(source_bytes)}
    if hashes["runShSha256"] != EXPECTED_ASR_RUN_SHA256 or hashes["sensevoicePySha256"] != EXPECTED_ASR_SOURCE_SHA256:
        raise ValueError("local ASR wrapper changed since its offline-only source review")
    # Pinned files are a local ffmpeg -> sherpa-onnx OfflineRecognizer path with a
    # fixed on-disk model; neither source uses credentials or network clients.
    return hashes


def load_result_document(path: pathlib.Path) -> dict[str, object]:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {"schemaVersion": 2, "results": {}}
    except OSError as exc:
        raise ValueError(f"refusing to overwrite inaccessible result JSON at {path}: {type(exc).__name__}") from None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"refusing to overwrite non-regular result path at {path}")
    try:
        raw = path.read_bytes()
        document = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"refusing to overwrite unreadable result JSON at {path}: {type(exc).__name__}") from None
    if not isinstance(document, dict):
        raise ValueError(f"refusing to overwrite non-object result JSON at {path}")
    if "results" in document and not isinstance(document["results"], dict):
        raise ValueError(f"refusing to overwrite malformed results object at {path}")
    return document


def save_result(path: pathlib.Path, key: str, value: dict[str, object]) -> None:
    document = load_result_document(path)
    results = document.setdefault("results", {})
    assert isinstance(results, dict)
    results[key] = value
    document.update({
        "schemaVersion": 2,
        "updatedAtUtc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "textBytes": len(TEXT_BYTES),
        "source": str(CANDIDATE),
        "sourceSha256": EXPECTED_CANDIDATE_SHA256,
        "networkUsed": False,
        "productionApiOrDatabaseUsed": False,
        "limits": {
            "perChildWallSeconds": WALL_TIMEOUT_SECONDS,
            "perProcessCpuSecondsHard": MAX_CPU_SECONDS,
            "addressSpaceBytes": MEMORY_BYTES,
            "runsAreSequential": True,
        },
    })
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(document, output, indent=2, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp_name, path)
        path.chmod(0o600)
    except BaseException:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def verify_fail_closed_json_behavior(private_dir: str) -> None:
    bad_path = pathlib.Path(private_dir) / "bad-results.json"
    bad_bytes = b'{"results": not-json\n'
    bad_path.write_bytes(bad_bytes)
    try:
        save_result(bad_path, "must-not-appear", {"status": "ok"})
    except ValueError:
        if bad_path.read_bytes() != bad_bytes:
            raise AssertionError("malformed JSON was changed before rejection") from None
    else:
        raise AssertionError("malformed JSON was silently accepted")


def candidate_source_for_threads(threads: int, private_dir: str) -> tuple[pathlib.Path, str, bool]:
    source_bytes = CANDIDATE.read_bytes()
    actual_hash = sha256(source_bytes)
    if actual_hash != EXPECTED_CANDIDATE_SHA256:
        raise ValueError(f"candidate source hash mismatch: {actual_hash}")
    marker = b"num_threads=4,"
    if source_bytes.count(marker) != 1:
        raise ValueError("candidate must contain exactly one num_threads=4 setting")
    if threads == 4:
        return CANDIDATE, actual_hash, False
    derived = source_bytes.replace(marker, f"num_threads={threads},".encode("ascii"), 1)
    if derived.replace(f"num_threads={threads},".encode("ascii"), marker, 1) != source_bytes:
        raise ValueError("thread variant differs from candidate by more than its thread setting")
    path = pathlib.Path(private_dir) / f"synthesize-threads-{threads}.py"
    path.write_bytes(derived)
    path.chmod(0o600)
    return path, sha256(derived), True


def run_asr(wav_path: pathlib.Path, private_dir: str) -> dict[str, object]:
    provenance = ensure_asr_is_the_reviewed_offline_wrapper()
    code, stdout, stderr, wall_ms = run_bounded(
        [str(ASR_RUN), str(wav_path)], input_bytes=None, cwd=private_dir, timeout=90
    )
    recognized = stdout.decode("utf-8", "replace").strip()
    return {
        "status": "ok" if code == 0 and bool(recognized) else "failed",
        "exitCode": code,
        "wallMs": round(wall_ms, 3),
        "recognizedText": recognized[:1000],
        "stderr": stderr[:200].decode("utf-8", "replace"),
        "offlineWrapper": provenance,
    }


def run_once(threads: int, run_number: int, do_asr: bool) -> dict[str, object]:
    result: dict[str, object] = {
        "status": "failed",
        "threads": threads,
        "run": run_number,
        "textBytes": len(TEXT_BYTES),
        "textPrefix": "test_",
    }
    with tempfile.TemporaryDirectory(prefix="passport-tts-candidate-", dir="/tmp") as private_dir:
        source_path, source_hash, derived = candidate_source_for_threads(threads, private_dir)
        result.update({"rendererSourceSha256": source_hash, "derivedOnlyByNumThreads": derived})
        started = time.perf_counter()
        try:
            code, wav_bytes, stderr, synth_wall_ms = run_bounded(
                [str(PYTHON), "-I", str(source_path)], input_bytes=TEXT_BYTES, cwd=private_dir
            )
        except ChildTimedOut:
            result.update({"status": "timeout", "synthWallMs": round((time.perf_counter() - started) * 1000, 3)})
            return result
        result["synthWallMs"] = round(synth_wall_ms, 3)
        if code != 0:
            result.update({"status": "failed", "rendererExitCode": code, "stderr": stderr[:200].decode("utf-8", "replace")})
            return result
        wave_info = inspect_wave(wav_bytes)
        pcm, ffmpeg_ms, pcm_info = convert_to_pcm(wav_bytes, private_dir)
        result.update({"wav": wave_info, "ffmpegMs": round(ffmpeg_ms, 3), "pcm24k": pcm_info})
        if do_asr:
            wav_path = pathlib.Path(private_dir) / "candidate-for-asr.wav"
            wav_path.write_bytes(wav_bytes)
            wav_path.chmod(0o600)
            result["asr"] = run_asr(wav_path, private_dir)
        result["totalWallMs"] = round((time.perf_counter() - started) * 1000, 3)
        result["status"] = "ok" if "asr" not in result or result["asr"]["status"] == "ok" else "asr_failed"
    return result


def main() -> int:
    if not (150 <= len(TEXT_BYTES) <= 180) or not TEXT_BYTES.startswith(b"test_"):
        raise SystemExit("fixed benchmark input must be about 165 bytes and start with test_")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--threads", type=int, choices=(1, 2, 4), default=4)
    parser.add_argument("--repetitions", type=int, choices=(1, 2, 3, 4, 5), default=3)
    parser.add_argument("--asr", action="store_true", help="run the reviewed local offline ASR on the first output")
    parser.add_argument("--self-test-json", action="store_true", help="test fail-closed JSON handling in private /tmp")
    args = parser.parse_args()
    if args.self_test_json:
        with tempfile.TemporaryDirectory(prefix="passport-tts-json-check-", dir="/tmp") as private_dir:
            verify_fail_closed_json_behavior(private_dir)
        print("fail-closed JSON check passed; malformed file preserved", flush=True)
        return 0
    if not PYTHON.is_file() or not FFMPEG.is_file() or not CANDIDATE.is_file():
        raise SystemExit("candidate renderer, installed offline Python, or ffmpeg is missing")
    source_hash = sha256(CANDIDATE.read_bytes())
    if source_hash != EXPECTED_CANDIDATE_SHA256:
        raise SystemExit(f"candidate source hash mismatch: {source_hash}")
    if len(TEXT_BYTES) != 167:
        raise SystemExit(f"fixed test text changed unexpectedly: {len(TEXT_BYTES)} bytes")

    overall_ok = True
    for run_number in range(1, args.repetitions + 1):
        result = run_once(args.threads, run_number, args.asr and run_number == 1)
        key = f"candidate_threads{args.threads}_run{run_number}"
        save_result(EVIDENCE, key, result)
        print(json.dumps({"resultKey": key, **result}, ensure_ascii=False, sort_keys=True), flush=True)
        overall_ok = overall_ok and result.get("status") == "ok"
    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
