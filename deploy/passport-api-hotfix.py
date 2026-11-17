#!/usr/bin/env python3
"""Fixed, fail-closed installer for the reviewed Passport main API artifact.

The deployment target, systemd unit, provenance receipt paths, and reviewed
artifact hashes are constants. There is deliberately no --source option.
Until source_provenance pins every release input below, plan/apply refuse to
proceed. The script never reads application environment files or a database.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import shlex
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
API = Path("/home/ubuntu/growdesk/bin/growdesk-api")
SERVICE = "growdesk-api.service"
UNIT_FRAGMENT = "/etc/systemd/system/growdesk-api.service"
UNIT_LAUNCHER = "/home/ubuntu/growdesk/push-releases/web-push-20261006/server/environment-launch.py"
UNIT_WORKDIR = "/home/ubuntu/growdesk"
READY_URL = "http://127.0.0.1:3081/health/ready"
STATE_PARENT = Path("/var/lib/growdesk-passport")
STATE = STATE_PARENT / "api-hotfix-20261023"
LOCK = STATE_PARENT / "install.lock"

OLD_API_SHA = "f0bf9f85bc7e347a2aca6024bbbc846bdbe9d43c5cb710e9092e2a466c802462"

# These pins are intentionally empty until source_provenance provides its
# final, independently reviewed release receipt. --apply cannot pass with any
# missing value. Fill these constants only from that receipt; never from CLI.
ARTIFACT: Path | None = Path("/tmp/growdesk-passport-hotfix-0dwon0h6-build/growdesk-api")
NEW_API_SHA: str | None = "bf1684a189afba2dbb0fe2fbc418e144a7c6a2f154805210ac0f54658daca68e"
SOURCE_GATE_RECEIPT: Path | None = ROOT / "evidence/tasks/PASSPORT_TTS_FIX_20261023/github-source-recovery-20261023.md"
SOURCE_GATE_SHA256: str | None = "6c3a37b886f8de28bea59a4ddfe43a5f1a2c7467548d52745b9733e6fddcaf8f"
SOURCE_BASELINE_RECEIPT: Path | None = ROOT / "evidence/tasks/PASSPORT_TTS_FIX_20261023/source-baseline.json"
SOURCE_BASELINE_SHA256: str | None = "14dcbb3dc05db30a5708ddeb6508dadf625826e343986d85281f44a349ddb145"
OWNED_PG_RECEIPT: Path | None = ROOT / "evidence/tasks/PASSPORT_TTS_FIX_20261023/passport-owned-pg-integration.json"
OWNED_PG_SHA256: str | None = "70c4fda40f6346f031f695caa3a0337323ba36918714ff3eb3a509f76336a23b"
BUILD_RECEIPT: Path | None = ROOT / "evidence/tasks/PASSPORT_TTS_FIX_20261023/verified-candidate-build-20261023.json"
BUILD_RECEIPT_SHA256: str | None = "10357a2e8d29e317b49feb8d3e488639085d15b4d8d8e2819dacd5fa52bed50e"
REVIEW_RECEIPT: Path | None = ROOT / "evidence/tasks/PASSPORT_TTS_FIX_20261023/verified-candidate-independent-review-20261023.md"
REVIEW_RECEIPT_SHA256: str | None = "a9d7ff12c9f0ae9cf8760d87f2448d423c4c82e3a05c410c369564c3dbcfe5ec"

EXPECTED_REQUIRES = frozenset({"system.slice", "-.mount", "sysinit.target"})
EXPECTED_WANTS = frozenset({"network-online.target", "docker.service"})
PROPAGATING_PROPERTIES = (
    "BindsTo", "PartOf", "Triggers", "TriggeredBy", "PropagatesStopTo",
    "PropagatesReloadTo",
)
RESTART_HOOK_PROPERTIES = (
    "ExecCondition", "ExecStartPre", "ExecStartPost", "ExecStop", "ExecStopPost",
    "OnFailure", "OnSuccess",
)
EXPECTED_DROPINS = "/etc/systemd/system/growdesk-api.service.d/40-web-push.conf"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha(path: Path) -> str:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError(f"not a regular file: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def protected_file(path: Path) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise RuntimeError(f"unprotected root-private file: {path}")
    return path.read_bytes()


def protected_directory(path: Path) -> None:
    for current in (path, *path.parents):
        info = current.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError(f"unprotected install directory: {current}")


def protected_private_directory(path: Path) -> None:
    protected_directory(path)
    info = path.lstat()
    if info.st_uid != 0 or info.st_mode & 0o077:
        raise RuntimeError(f"install state directory is not root-private: {path}")


def target_file(path: Path | None = None) -> tuple[bytes, os.stat_result]:
    """Read only a regular, non-writable-by-others ubuntu-owned API target."""
    path = API if path is None else path
    expected = pwd.getpwnam("ubuntu")
    for parent in reversed(path.parents):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022:
            raise RuntimeError(f"unsafe API parent directory: {parent}")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != expected.pw_uid
            or info.st_gid != expected.pw_gid or info.st_mode & 0o022
            or info.st_mode & (stat.S_ISUID | stat.S_ISGID)):
        raise RuntimeError(f"unsafe API binary target: {path}")
    return path.read_bytes(), info


def current_api_sha() -> str:
    data, _ = target_file()
    return sha(data)


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    protected_directory(path.parent)
    descriptor, name = tempfile.mkstemp(prefix=".passport-api-hotfix-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            os.fchown(stream.fileno(), 0, 0)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        sync_directory(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def atomic_api_write(data: bytes, metadata: dict[str, int], expected_sha: str) -> None:
    """CAS the fixed API target and retain its owner, group, and mode."""
    actual, info = target_file()
    if sha(actual) != expected_sha:
        raise RuntimeError("concurrent API binary change detected")
    if (info.st_uid != metadata["uid"] or info.st_gid != metadata["gid"]
            or stat.S_IMODE(info.st_mode) != metadata["mode"]):
        raise RuntimeError("API binary metadata changed since receipt")
    descriptor, name = tempfile.mkstemp(prefix=".growdesk-api-hotfix-", dir=API.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), metadata["mode"])
            os.fchown(stream.fileno(), metadata["uid"], metadata["gid"])
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # Re-check immediately before replace. The deployment lock serializes
        # this helper with the Passport renderer installer; the hash guard
        # also preserves any known concurrent operator change.
        if current_api_sha() != expected_sha:
            raise RuntimeError("concurrent API binary change detected before replace")
        os.replace(name, API)
        sync_directory(API.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextmanager
def deployment_lock():
    if os.geteuid() != 0:
        raise RuntimeError("system changes require root")
    protected_directory(STATE_PARENT.parent)
    STATE_PARENT.mkdir(mode=0o700, exist_ok=True)
    protected_private_directory(STATE_PARENT)
    descriptor = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise RuntimeError("unprotected deployment lock")
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def configured_pins() -> dict[str, object]:
    pins = {
        "artifact": ARTIFACT,
        "new_api_sha256": NEW_API_SHA,
        "source_gate_receipt": SOURCE_GATE_RECEIPT,
        "source_gate_sha256": SOURCE_GATE_SHA256,
        "source_baseline_receipt": SOURCE_BASELINE_RECEIPT,
        "source_baseline_sha256": SOURCE_BASELINE_SHA256,
        "owned_pg_receipt": OWNED_PG_RECEIPT,
        "owned_pg_sha256": OWNED_PG_SHA256,
        "build_receipt": BUILD_RECEIPT,
        "build_receipt_sha256": BUILD_RECEIPT_SHA256,
        "review_receipt": REVIEW_RECEIPT,
        "review_receipt_sha256": REVIEW_RECEIPT_SHA256,
    }
    missing = [key for key, value in pins.items() if value is None]
    if missing:
        raise RuntimeError("release pins incomplete; refusing operation: " + ", ".join(missing))
    for key in ("new_api_sha256", "source_gate_sha256", "source_baseline_sha256", "owned_pg_sha256",
                "build_receipt_sha256", "review_receipt_sha256"):
        value = pins[key]
        if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise RuntimeError(f"invalid fixed release pin: {key}")
    if pins["new_api_sha256"] == OLD_API_SHA:
        raise RuntimeError("new API hash equals currently pinned API hash")
    return pins


def read_pinned_bytes(path: Path, expected_sha: str, label: str) -> tuple[bytes, str]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError(f"{label} receipt is not a regular file")
    raw = path.read_bytes()
    actual = sha(raw)
    if actual != expected_sha:
        raise RuntimeError(f"{label} receipt changed since independent review")
    return raw, actual


def read_pinned_json(path: Path, expected_sha: str, label: str) -> tuple[dict, str]:
    raw, actual = read_pinned_bytes(path, expected_sha, label)
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"{label} receipt is not valid JSON") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} receipt must be a JSON object")
    return value, actual


def provenance() -> dict[str, object]:
    pins = configured_pins()
    artifact = pins["artifact"]
    assert isinstance(artifact, Path)
    artifact_sha = file_sha(artifact)
    if artifact_sha != pins["new_api_sha256"]:
        raise RuntimeError("fixed candidate artifact hash mismatch")
    source_report, source_receipt_sha = read_pinned_bytes(
        pins["source_gate_receipt"], pins["source_gate_sha256"], "source gate")
    if b"200 source inputs" not in source_report or b"12 hash-checked overlay" not in source_report or b"207 unique files" not in source_report:
        raise RuntimeError("pinned source gate report does not document the complete source/build set")
    source_baseline, source_baseline_sha = read_pinned_json(
        pins["source_baseline_receipt"], pins["source_baseline_sha256"], "source baseline")
    if not isinstance(source_baseline.get("baselineInputs"), dict) or len(source_baseline["baselineInputs"]) != 200:
        raise RuntimeError("pinned source baseline does not contain exactly 200 inputs")
    owned_pg, owned_pg_sha = read_pinned_json(
        pins["owned_pg_receipt"], pins["owned_pg_sha256"], "owned PostgreSQL integration")
    if (owned_pg.get("status") != "PASS" or owned_pg.get("top_level_pass") != 4
            or owned_pg.get("fail_events") != 0 or owned_pg.get("skip_events") != 0
            or owned_pg.get("external_provider_calls") is not False):
        raise RuntimeError("owned PostgreSQL integration receipt is not a complete isolated PASS")
    guard = owned_pg.get("database_guard")
    if not isinstance(guard, dict) or guard.get("host") != "127.0.0.1" or guard.get("database_and_role_exact_match") is not True:
        raise RuntimeError("owned PostgreSQL integration receipt has an unsafe database guard")
    build_receipt, build_receipt_sha = read_pinned_json(
        pins["build_receipt"], pins["build_receipt_sha256"], "candidate build")
    review_report, review_receipt_sha = read_pinned_bytes(
        pins["review_receipt"], pins["review_receipt_sha256"], "independent review")
    # Checksum pins establish exact evidence bytes; semantic checks prevent a
    # negative/incomplete receipt from being accidentally pinned.
    if build_receipt.get("source_status") != "IMPLEMENTED_NOT_REVIEWED" or build_receipt.get("deployment_status") != "NOT_DEPLOYED":
        raise RuntimeError("candidate build receipt has an unexpected implementation/deployment status")
    source_gate = build_receipt.get("source_gate")
    if not isinstance(source_gate, dict) or source_gate.get("status") != "PASS":
        raise RuntimeError("build receipt source gate is not PASS")
    positive_gate = source_gate.get("positive_gate_receipt")
    baseline_gate = source_gate.get("source_baseline_receipt")
    tree_audit = source_gate.get("candidate_tree_audit")
    if (not isinstance(positive_gate, dict) or positive_gate.get("sha256") != pins["source_gate_sha256"]
            or not isinstance(baseline_gate, dict) or baseline_gate.get("sha256") != pins["source_baseline_sha256"]
            or not isinstance(tree_audit, dict) or tree_audit.get("baseline_inputs") != 200
            or tree_audit.get("hash_checked_overlays") != 12 or tree_audit.get("expected_union_files") != 207
            or tree_audit.get("actual_files") != 207 or tree_audit.get("exact_union") is not True
            or tree_audit.get("extra_paths") != 0 or tree_audit.get("symlinks") != 0
            or tree_audit.get("hash_mismatches") != 0):
        raise RuntimeError("build receipt source-tree provenance is incomplete")
    build = build_receipt.get("build")
    if (not isinstance(build, dict) or build.get("status") != "PASS" or build.get("deployed") is not False
            or build.get("binary") != str(artifact) or build.get("binary_sha256") != artifact_sha
            or build.get("target") != "linux/arm64"):
        raise RuntimeError("candidate build receipt does not match the fixed undeployed artifact")
    validation = build_receipt.get("validation")
    if not isinstance(validation, dict):
        raise RuntimeError("candidate build receipt has no validation summary")
    full = validation.get("full_go_test_all", {})
    race = validation.get("connection_request_id_and_stream_race", {})
    pg = validation.get("owned_passport_postgres_integration", {})
    if (full.get("status") != "PASS_WITH_RECORDED_SKIPS" or full.get("pass_events") != 444
            or full.get("skip_events") != 17 or full.get("fail_events") != 0
            or race.get("status") != "PASS" or race.get("pass_events") != 28
            or race.get("skip_events") != 0 or race.get("fail_events") != 0
            or pg.get("status") != "PASS" or pg.get("top_level_suites") != 4
            or pg.get("subtests") != 25 or pg.get("pass_events") != 29
            or pg.get("skip_events") != 0 or pg.get("fail_events") != 0
            or pg.get("external_provider_calls") is not False
            or pg.get("receipt_sha256") != pins["owned_pg_sha256"]):
        raise RuntimeError("candidate build receipt validation results do not match the reviewed evidence")
    independent_review = build_receipt.get("independent_review")
    if (not isinstance(independent_review, dict) or independent_review.get("status") != "PASS"
            or independent_review.get("p1_findings") != 0 or independent_review.get("p2_findings") != 0
            or independent_review.get("receipt_sha256") != review_receipt_sha
            or independent_review.get("receipt_path") != pins["review_receipt"].name
            or artifact_sha.encode() not in review_report
            or b"0 P1 findings, 0 P2 findings" not in review_report):
        raise RuntimeError("independent review receipt is not PASS")
    safety = build_receipt.get("safety_boundary")
    if (not isinstance(safety, dict) or safety.get("production_database_or_api_used") is not False
            or safety.get("production_secrets_or_environment_read") is not False
            or safety.get("external_paid_provider_called") is not False
            or safety.get("main_api_replaced_or_restarted") is not False
            or safety.get("go_candidate_installed") is not False):
        raise RuntimeError("candidate evidence does not preserve the no-production-use boundary")
    return {
        "artifact": str(artifact), "apiSha256": artifact_sha,
        "sourceGateReceipt": str(pins["source_gate_receipt"]),
        "sourceGateReceiptSha256": source_receipt_sha,
        "sourceBaselineReceipt": str(pins["source_baseline_receipt"]),
        "sourceBaselineReceiptSha256": source_baseline_sha,
        "ownedPgReceipt": str(pins["owned_pg_receipt"]),
        "ownedPgReceiptSha256": owned_pg_sha,
        "buildReceipt": str(pins["build_receipt"]),
        "buildReceiptSha256": build_receipt_sha,
        "reviewReceipt": str(pins["review_receipt"]),
        "reviewReceiptSha256": review_receipt_sha,
    }


def unit_properties() -> dict[str, str]:
    props = (
        "FragmentPath", "ExecStart", "User", "WorkingDirectory", "Requires", "Wants",
        "Type", "DropInPaths", "FailureAction", "SuccessAction", "StartLimitAction",
        *PROPAGATING_PROPERTIES, *RESTART_HOOK_PROPERTIES,
    )
    result = subprocess.run(
        ["systemctl", "show", SERVICE, "--no-pager", *(f"--property={p}" for p in props)],
        check=True, text=True, capture_output=True,
    )
    parsed = {}
    for line in result.stdout.splitlines():
        name, sep, value = line.partition("=")
        if sep:
            parsed[name] = value
    return parsed


def validate_unit() -> dict[str, str]:
    props = unit_properties()
    expected = {
        "FragmentPath": UNIT_FRAGMENT,
        "User": "ubuntu",
        "WorkingDirectory": UNIT_WORKDIR,
        "Type": "simple",
        "DropInPaths": EXPECTED_DROPINS,
        "FailureAction": "none",
        "SuccessAction": "none",
        "StartLimitAction": "none",
        "Requires": " ".join(sorted(EXPECTED_REQUIRES)),
        "Wants": " ".join(sorted(EXPECTED_WANTS)),
    }
    for name, value in expected.items():
        actual = props.get(name, "")
        if name in ("Requires", "Wants"):
            if frozenset(actual.split()) != frozenset(value.split()):
                raise RuntimeError(f"{SERVICE} {name} dependency set changed")
        elif actual != value:
            raise RuntimeError(f"{SERVICE} {name} changed")
    exec_start = props.get("ExecStart", "").strip()
    if not (exec_start.startswith("{") and exec_start.endswith("}")):
        raise RuntimeError(f"{SERVICE} ExecStart metadata is not in the expected systemd form")
    exec_fields = {}
    for field in exec_start[1:-1].split(";"):
        name, sep, value = field.strip().partition("=")
        if sep:
            exec_fields[name] = value.strip()
    try:
        argv = shlex.split(exec_fields["argv[]"])
    except (KeyError, ValueError) as exc:
        raise RuntimeError(f"{SERVICE} ExecStart argv could not be parsed") from exc
    if exec_fields.get("path") != "/usr/bin/python3" or argv != ["/usr/bin/python3", UNIT_LAUNCHER, str(API)]:
        raise RuntimeError(f"{SERVICE} no longer uses the pinned environment launcher and API binary")
    for name in PROPAGATING_PROPERTIES:
        if props.get(name, ""):
            raise RuntimeError(f"{SERVICE} has an unexpected linked-unit relationship: {name}")
    for name in RESTART_HOOK_PROPERTIES:
        if props.get(name, ""):
            raise RuntimeError(f"{SERVICE} has an unexpected restart hook: {name}")
    return props


def plan() -> dict[str, object]:
    release = provenance()
    old, metadata = target_file()
    old_sha = sha(old)
    if old_sha != OLD_API_SHA:
        raise RuntimeError("main API changed since review; refusing to overwrite")
    unit = validate_unit()
    return {
        "oldApiSha256": old_sha,
        "newApiSha256": release["apiSha256"],
        "artifact": release["artifact"],
        "sourceGateReceiptSha256": release["sourceGateReceiptSha256"],
        "sourceBaselineReceiptSha256": release["sourceBaselineReceiptSha256"],
        "ownedPgReceiptSha256": release["ownedPgReceiptSha256"],
        "buildReceiptSha256": release["buildReceiptSha256"],
        "reviewReceiptSha256": release["reviewReceiptSha256"],
        "targetOwnerUid": metadata.st_uid,
        "targetOwnerGid": metadata.st_gid,
        "targetMode": stat.S_IMODE(metadata.st_mode),
        "service": SERVICE,
        "unitFragment": unit["FragmentPath"],
        "readyUrl": READY_URL,
        "stateDirectory": str(STATE),
        "willRestartOnly": [SERVICE],
    }


def update_receipt(receipt: dict) -> None:
    atomic_write(STATE / "receipt.json", (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode())


def restart_service() -> None:
    subprocess.run(["systemctl", "restart", SERVICE], check=True)


def ready_check(timeout_seconds: float = 45.0) -> None:
    end = time.monotonic() + timeout_seconds
    last = "not checked"
    class RejectRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, request, response, code, message, headers, new_url):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), RejectRedirect())
    while time.monotonic() < end:
        try:
            request = urllib.request.Request(READY_URL, headers={"Cache-Control": "no-cache"})
            with opener.open(request, timeout=2.0) as response:
                if response.status == 200:
                    return
                last = f"HTTP {response.status}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = type(exc).__name__
        time.sleep(1.0)
    raise RuntimeError(f"main API readiness check timed out ({last})")


def load_receipt() -> dict:
    protected_private_directory(STATE)
    value = json.loads(protected_file(STATE / "receipt.json"))
    if not isinstance(value, dict) or value.get("service") != SERVICE or value.get("target") != str(API):
        raise RuntimeError("invalid API deployment receipt")
    if value.get("oldApiSha256") != OLD_API_SHA or value.get("newApiSha256") != NEW_API_SHA:
        raise RuntimeError("API deployment receipt hash pins mismatch")
    if value.get("sourceGateReceiptSha256") != SOURCE_GATE_SHA256:
        raise RuntimeError("API deployment receipt source gate pin mismatch")
    if value.get("sourceBaselineReceiptSha256") != SOURCE_BASELINE_SHA256 or value.get("ownedPgReceiptSha256") != OWNED_PG_SHA256:
        raise RuntimeError("API deployment receipt source baseline/PG pin mismatch")
    if value.get("buildReceiptSha256") != BUILD_RECEIPT_SHA256 or value.get("reviewReceiptSha256") != REVIEW_RECEIPT_SHA256:
        raise RuntimeError("API deployment receipt review/build pin mismatch")
    return value


def rollback(restart: bool = True) -> dict[str, object]:
    if os.geteuid() != 0:
        raise RuntimeError("rollback requires root")
    receipt = load_receipt()
    before, after = receipt["oldApiSha256"], receipt["newApiSha256"]
    current, metadata = target_file()
    actual = sha(current)
    if actual not in (before, after):
        raise RuntimeError("post-install API change detected; refusing to overwrite")
    backup = protected_file(STATE / "growdesk-api.before")
    if sha(backup) != before:
        raise RuntimeError("main API rollback backup hash mismatch")
    if actual == after:
        atomic_api_write(backup, receipt["targetMetadata"], after)
        receipt["status"] = "rollback_replaced"
        update_receipt(receipt)
        if restart:
            validate_unit()
            restart_service()
            ready_check()
    elif restart and receipt.get("status") in ("replaced", "applied", "rollback_replaced"):
        # The old binary is already present, but a prior interruption may
        # have restarted the unit before the receipt was updated.
        validate_unit()
        restart_service()
        ready_check()
    receipt["status"] = "rolled_back"
    update_receipt(receipt)
    return {"rolledBack": True, "apiSha256": before, "serviceRestarted": bool(restart)}


def apply(change: dict) -> dict[str, object]:
    if os.geteuid() != 0:
        raise RuntimeError("applying the main API binary requires root")
    # Recheck all fixed inputs and live preconditions inside the global lock.
    change = plan()
    if STATE.exists() or STATE.is_symlink():
        raise RuntimeError(f"deployment state already exists: {STATE}")
    release = provenance()
    artifact = Path(release["artifact"])
    new_api = artifact.read_bytes()
    if sha(new_api) != change["newApiSha256"]:
        raise RuntimeError("candidate changed after preflight")
    old_api, metadata = target_file()
    STATE.mkdir(mode=0o700)
    protected_private_directory(STATE)
    sync_directory(STATE_PARENT)
    atomic_write(STATE / "growdesk-api.before", old_api)
    receipt = {
        "schema": 1, "status": "prepared", "target": str(API), "service": SERVICE,
        "oldApiSha256": OLD_API_SHA, "newApiSha256": change["newApiSha256"],
        "sourceGateReceiptSha256": change["sourceGateReceiptSha256"],
        "sourceBaselineReceiptSha256": change["sourceBaselineReceiptSha256"],
        "ownedPgReceiptSha256": change["ownedPgReceiptSha256"],
        "buildReceiptSha256": change["buildReceiptSha256"],
        "reviewReceiptSha256": change["reviewReceiptSha256"],
        "artifact": change["artifact"], "unitFragment": change["unitFragment"],
        "readyUrl": READY_URL,
        "targetMetadata": {"uid": metadata.st_uid, "gid": metadata.st_gid, "mode": stat.S_IMODE(metadata.st_mode)},
        "apiRestarted": False,
    }
    # Persist backup and journal before first target mutation.
    update_receipt(receipt)
    try:
        validate_unit()
        atomic_api_write(new_api, receipt["targetMetadata"], OLD_API_SHA)
        receipt["status"] = "replaced"
        update_receipt(receipt)
        if current_api_sha() != change["newApiSha256"]:
            raise RuntimeError("installed main API hash verification failed")
        validate_unit()
        restart_service()
        receipt["apiRestarted"] = True
        update_receipt(receipt)
        ready_check()
        receipt["status"] = "applied"
        update_receipt(receipt)
        return {"applied": True, "apiSha256": change["newApiSha256"], "service": SERVICE}
    except BaseException:
        # Restore only when the live target is still one of the reviewed
        # hashes. rollback refuses unknown concurrent operator changes.
        try:
            rollback(restart=current_api_sha() == change["newApiSha256"] or receipt["apiRestarted"])
        except BaseException as rollback_error:
            receipt["status"] = "rollback_failed"
            receipt["rollbackError"] = type(rollback_error).__name__
            update_receipt(receipt)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    if args.rollback:
        with deployment_lock():
            print(json.dumps(rollback(), sort_keys=True))
        return
    if args.apply:
        with deployment_lock():
            print(json.dumps(apply(plan()), sort_keys=True))
        return
    print(json.dumps({"mode": "plan", **plan()}, sort_keys=True))


if __name__ == "__main__":
    main()
