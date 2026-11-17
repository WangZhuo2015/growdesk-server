#!/usr/bin/env python3
"""Fixed Web-only publisher for the unified settings release.

The artifact, release location, existing unit baseline, and additive drop-in
are pinned below. This tool never reads application environment files,
profiles, databases, or unit Environment properties. Prepare/audit are
read-only with respect to services; apply/rollback only restart baby-panel.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import shlex
import stat
import subprocess
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SOURCE_WEB_PACKAGE = Path("/tmp/growdesk-unified-settings-web-detached-20261023")
ARTIFACT_MANIFEST = ROOT / "evidence/tasks/UNIFIED_SETTINGS_PAGE_20261023/artifact-manifest.json"
ARTIFACT_MANIFEST_SHA256 = "c3e26ba1facef020573dabd32ca16dc51fcfb40193443d3ca406675c9674bc8c"
SOURCE_MANIFEST = ROOT / "evidence/tasks/UNIFIED_SETTINGS_PAGE_20261023/source-manifest.json"
SOURCE_MANIFEST_SHA256 = "0f8a6a3a513310e949a865d076e05903d58753d833f51a678c9b8ebfad7dae45"
UI_DONORS = {
    "app/(main)/settings/page.tsx": "2f8f618dcb7d0a524c3364c0acb0b60acb05f79015b6183466acb98d8774f761",
    "components/ui/ChatGPTPlanControls.tsx": "0adee3596fd2474cb761a79852eec909739364615011edaf2c4fc41da6d1bfda",
    "components/ui/LlmFeaturePreferences.tsx": "40ef4c378761b78a9bbf267aa38c5cad2e21a6a9e146c8ab38bc93fea04353d8",
    "components/ui/QuickAiModal.tsx": "44ef601785fec580067174ad86b58cbecf8eb169bb0802c7d2e0f0969f23538c",
    "components/navigation/DesktopSidebar.tsx": "c98c3f9af24825b3a88a1af731690140622ca9885d207e0eb507639289f7cba3",
    "components/navigation/BottomNav.tsx": "9468a1f104c2e9bbbba73b97c38cc94c3554abc333f4e6dfdc68405fc50b2721",
}

RELEASE_ROOT = Path("/home/ubuntu/growdesk/unified-settings-releases/20261023")
RELEASE_WEB = RELEASE_ROOT / "web"
RELEASE_LAUNCHER = RELEASE_ROOT / "launchers/launch-web.py"
RELEASE_OVERRIDE = RELEASE_ROOT / "launchers/override.conf"
RELEASE_ARTIFACT_MANIFEST = RELEASE_ROOT / "artifact-manifest.json"
RELEASE_SOURCE_MANIFEST = RELEASE_ROOT / "source-manifest.json"

LAUNCHER_SOURCE = ROOT / "deploy/unified-settings-20261023/launch-web.py"
LAUNCHER_SHA256 = "dd40e9c8bc1551cadc06ea5ff7f5b850d2f2e49552e24afd3ed192e0409ec4ab"
OVERRIDE_SOURCE = ROOT / "deploy/unified-settings-20261023/override.conf"
OVERRIDE_SHA256 = "384af92e7b8d018034ab03b2c58f666374d1255b655b2f97c758a2624b30ab91"

HELPER_PATH = ROOT / "deploy/passport-api-hotfix.py"
HELPER_SHA256 = "344ffea5a1ff1e065bbca09426eee7b8a93d9d1c8f6ed21badf1f0ac99dfb69e"
STATE_PARENT = Path("/var/lib/growdesk-unified-settings")
STATE = STATE_PARENT / "20261023"
LOCK = STATE_PARENT / "install.lock"
RECEIPT = STATE / "receipt.json"

SERVICE = "baby-panel.service"
UNIT_FRAGMENT = "/etc/systemd/system/baby-panel.service"
UNIT_DIR = Path("/etc/systemd/system/baby-panel.service.d")
OLD_DROPIN = UNIT_DIR / "90-llm-settings-20261023.conf"
OLD_DROPIN_SHA256 = "752ece1b334255dd090e0d2f7419d8a63fa8ca6784f10258976ec9a8eb25d23a"
NEW_DROPIN = UNIT_DIR / "91-unified-settings-20261023.conf"
OLD_LAUNCHER = "/home/ubuntu/growdesk/llm-settings-releases/20261023/launchers/launch-web.py"
NEW_LAUNCHER = "/home/ubuntu/growdesk/unified-settings-releases/20261023/launchers/launch-web.py"
UNIT_WORKDIR = "/home/ubuntu/Github/baby_panel_for_cecilia"

PRESERVED_UNITS = (
    "growdesk-api.service",
    "growdesk-mcp-api.service",
    "growdesk-mcp-web.service",
)
RELATION_PROPERTIES = (
    "BindsTo", "PartOf", "ConsistsOf", "RequiredBy", "BoundBy",
    "Triggers", "TriggeredBy", "PropagatesStopTo", "PropagatesReloadTo",
    "ConflictedBy", "Upholds", "UpheldBy", "StopPropagatedFrom",
)
HOOK_PROPERTIES = (
    "ExecCondition", "ExecStartPost", "ExecStop", "ExecStopPost",
    "OnFailure", "OnSuccess",
)
UNIT_PROPERTIES = (
    "FragmentPath", "ExecStart", "ExecStartPre", "User", "Group", "WorkingDirectory", "Requires",
    "Wants", "Conflicts", "Type", "DropInPaths", "FailureAction", "SuccessAction",
    "StartLimitAction", *RELATION_PROPERTIES, *HOOK_PROPERTIES,
)
OLD_EXECSTARTPRE_ARGV = (
    "/bin/bash -c mkdir -p .next/standalone/public && cp -r public/* .next/standalone/public/ "
    "2>/dev/null; cp -r .next/static .next/standalone/.next/static 2>/dev/null || true"
)
WEB_HOST = "127.0.0.1"
WEB_PORT = 3088
READY_TIMEOUT_SECONDS = 20
MANIFEST_SCHEMA = {"candidate", "files", "links", "metadataAudit", "sourceManifestSha256"}
RELEASE_VERSION = "unified-settings-web-20261023"

_HELPER = None
_SYSTEMCTL = None


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError(f"expected regular file: {path}")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise RuntimeError(f"file changed while opening: {path}")
        digest = hashlib.sha256()
        while block := os.read(fd, 1024 * 1024):
            digest.update(block)
        return digest.hexdigest()
    finally:
        os.close(fd)


def _pinned_bytes(path: Path, expected: str, label: str) -> bytes:
    if not _valid_sha(expected):
        raise RuntimeError(f"fixed {label} pin is incomplete or invalid")
    if path.is_symlink():
        raise RuntimeError(f"{label} must not be a symlink")
    actual = _sha_file(path)
    if actual != expected:
        raise RuntimeError(f"{label} checksum differs from its fixed pin")
    return path.read_bytes()


def _valid_sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def configured_pins() -> dict[str, str]:
    pins = {
        "artifact_manifest": ARTIFACT_MANIFEST_SHA256,
        "source_manifest": SOURCE_MANIFEST_SHA256,
        "launcher": LAUNCHER_SHA256,
        "override": OVERRIDE_SHA256,
        "helper": HELPER_SHA256,
        "old_dropin": OLD_DROPIN_SHA256,
        **{f"ui:{path}": digest for path, digest in UI_DONORS.items()},
    }
    missing = [name for name, value in pins.items() if not _valid_sha(value)]
    if missing:
        raise RuntimeError("fixed release pins incomplete; refusing operation: " + ", ".join(missing))
    if set(UI_DONORS) != {
        "app/(main)/settings/page.tsx", "components/ui/ChatGPTPlanControls.tsx",
        "components/ui/LlmFeaturePreferences.tsx", "components/ui/QuickAiModal.tsx",
        "components/navigation/DesktopSidebar.tsx", "components/navigation/BottomNav.tsx",
    }:
        raise RuntimeError("fixed UI source donor set changed")
    return pins


def _safe_relative(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise RuntimeError(f"unsafe {label} path in manifest")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise RuntimeError(f"unsafe {label} path in manifest")
    return path.as_posix()


def _prohibited_data_path(relative: str) -> bool:
    path = PurePosixPath(relative)
    name = path.name.lower()
    if name == ".env" or (name.startswith(".env.") and name not in {".env.example", ".env.test.example"}):
        return True
    if name in {"llm-profiles.json", "chatgpt-plan.json"}:
        return True
    if ".data" in path.parts and name in {"chatgpt-plan.json", "llm-profiles.json"}:
        return True
    if name.endswith((".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm", ".sqlite-wal", ".sqlite-shm")):
        return True
    if name.endswith((".pem", ".key", ".p12", ".pfx")):
        return True
    return False


def _inventory(root: Path) -> tuple[dict[str, Path], dict[str, str]]:
    if root.is_symlink() or not root.is_dir():
        raise RuntimeError(f"package root must be a real directory: {root}")
    files: dict[str, Path] = {}
    links: dict[str, str] = {}

    def walk(directory: Path, prefix: str) -> None:
        with os.scandir(directory) as entries:
            for entry in entries:
                relative = f"{prefix}/{entry.name}" if prefix else entry.name
                safe = _safe_relative(relative, "package")
                path = directory / entry.name
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    target = os.readlink(path)
                    if not target or target.startswith("/") or "\\" in target or "\x00" in target:
                        raise RuntimeError(f"unsafe symlink target in package: {safe}")
                    resolved = (path.parent / target).resolve(strict=False)
                    if not resolved.is_relative_to(root.resolve()):
                        raise RuntimeError(f"package symlink escapes its root: {safe}")
                    links[safe] = target
                elif stat.S_ISDIR(info.st_mode):
                    walk(path, safe)
                elif stat.S_ISREG(info.st_mode):
                    if _prohibited_data_path(safe):
                        raise RuntimeError(f"prohibited runtime/private filename in package: {safe}")
                    files[safe] = path
                else:
                    raise RuntimeError(f"unsupported package entry type: {safe}")

    walk(root, "")
    return files, links


def _read_artifact_manifest() -> tuple[dict[str, Any], bytes]:
    raw = _pinned_bytes(ARTIFACT_MANIFEST, ARTIFACT_MANIFEST_SHA256, "artifact manifest")
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("pinned artifact manifest is invalid JSON") from exc
    if not isinstance(value, dict) or set(value) != MANIFEST_SCHEMA:
        raise RuntimeError("pinned artifact manifest has an unexpected schema")
    if value.get("candidate") != str(SOURCE_WEB_PACKAGE):
        raise RuntimeError("artifact manifest candidate path differs from the fixed package path")
    if value.get("metadataAudit") != "PASS":
        raise RuntimeError("artifact metadata audit is not PASS")
    if value.get("sourceManifestSha256") != SOURCE_MANIFEST_SHA256:
        raise RuntimeError("artifact manifest does not pin the fixed UI source manifest")
    files = value.get("files")
    links = value.get("links")
    if not isinstance(files, dict) or not files or not isinstance(links, dict):
        raise RuntimeError("artifact manifest file and link inventories are invalid")
    normalized_files: dict[str, str] = {}
    normalized_links: dict[str, str] = {}
    for name, digest in files.items():
        relative = _safe_relative(name, "file")
        if relative in normalized_files or relative in normalized_links or not _valid_sha(digest):
            raise RuntimeError("artifact manifest has duplicate or invalid file entries")
        if _prohibited_data_path(relative):
            raise RuntimeError(f"artifact manifest includes a prohibited runtime/private filename: {relative}")
        normalized_files[relative] = digest
    for name, target in links.items():
        relative = _safe_relative(name, "symlink")
        if relative in normalized_files or relative in normalized_links or not isinstance(target, str) or not target:
            raise RuntimeError("artifact manifest has duplicate or invalid symlink entries")
        normalized_links[relative] = target
    value["files"] = normalized_files
    value["links"] = normalized_links
    return value, raw


def verify_source_package() -> dict[str, Any]:
    configured_pins()
    artifact, raw = _read_artifact_manifest()
    source_raw = _pinned_bytes(SOURCE_MANIFEST, SOURCE_MANIFEST_SHA256, "UI source manifest")
    try:
        source = json.loads(source_raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("pinned UI source manifest is invalid JSON") from exc
    if not isinstance(source, dict) or source.get("status") != "IMPLEMENTED_NOT_REVIEWED":
        raise RuntimeError("UI source manifest has an unexpected implementation status")
    donors = source.get("uiDonors")
    if not isinstance(donors, dict) or any(donors.get(path) != digest for path, digest in UI_DONORS.items()):
        raise RuntimeError("UI source manifest donor hashes differ from the fixed source pins")
    if artifact["candidate"] != str(SOURCE_WEB_PACKAGE):
        raise RuntimeError("fixed package path mismatch")
    files, links = _inventory(SOURCE_WEB_PACKAGE)
    if set(files) != set(artifact["files"]) or links != artifact["links"]:
        raise RuntimeError("candidate package files or symlinks differ from the exact artifact manifest")
    root = SOURCE_WEB_PACKAGE.resolve()
    for relative, digest in artifact["files"].items():
        path = files[relative]
        if not path.resolve(strict=True).is_relative_to(root):
            raise RuntimeError(f"manifest file escapes candidate package: {relative}")
        if _sha_file(path) != digest:
            raise RuntimeError(f"candidate package checksum mismatch: {relative}")
    for relative, digest in UI_DONORS.items():
        if artifact["files"].get(relative) != digest:
            raise RuntimeError(f"artifact manifest UI donor checksum mismatch: {relative}")
    return {
        "artifactManifestSha256": _sha_bytes(raw),
        "sourceManifestSha256": _sha_bytes(source_raw),
        "fileCount": len(files),
        "symlinkCount": len(links),
        "uiDonorCount": len(UI_DONORS),
    }


def _copy_file(source: Path, destination: Path, expected_sha: str) -> None:
    data = _pinned_bytes(source, expected_sha, "release source")
    destination.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(destination, flags, 0o644)
    try:
        os.fchown(fd, os.getuid(), os.getgid())
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(fd)
    if _sha_file(destination) != expected_sha:
        raise RuntimeError(f"copied release source checksum mismatch: {destination.name}")


def _rename_noreplace(source: Path, destination: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        raise RuntimeError("atomic no-replace directory publication is unavailable")
    result = renameat2(-100, os.fsencode(source), -100, os.fsencode(destination), 1)
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(destination))


def _sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _verify_release_at(release_root: Path, allow_runtime: bool = False) -> dict[str, Any]:
    if release_root.is_symlink() or not release_root.is_dir():
        raise RuntimeError("fixed release root is missing or unsafe")
    manifest_path = release_root / "artifact-manifest.json"
    source_manifest_path = release_root / "source-manifest.json"
    manifest_raw = _pinned_bytes(manifest_path, ARTIFACT_MANIFEST_SHA256, "installed artifact manifest")
    source_raw = _pinned_bytes(source_manifest_path, SOURCE_MANIFEST_SHA256, "installed source manifest")
    launchers = release_root / "launchers"
    if launchers.is_symlink() or not launchers.is_dir():
        raise RuntimeError("installed launchers directory is missing or unsafe")
    if _sha_file(launchers / "launch-web.py") != LAUNCHER_SHA256:
        raise RuntimeError("installed Web launcher differs from its fixed pin")
    if _sha_file(launchers / "override.conf") != OVERRIDE_SHA256:
        raise RuntimeError("installed systemd override differs from its fixed pin")
    value = json.loads(manifest_raw)
    if value.get("candidate") != str(SOURCE_WEB_PACKAGE) or value.get("sourceManifestSha256") != SOURCE_MANIFEST_SHA256:
        raise RuntimeError("installed artifact manifest identity differs from fixed pins")
    web_root = release_root / "web"
    files, links = _inventory(web_root)
    expected_files = set(value["files"])
    expected_links = value["links"]
    if allow_runtime:
        missing_files = expected_files - set(files)
        extra_files = set(files) - expected_files
        missing_links = set(expected_links) - set(links)
        extra_links = set(links) - set(expected_links)
        runtime_extras = extra_files | extra_links
        if (missing_files or missing_links
                or any(not name.startswith((".next/", "data/")) for name in runtime_extras)):
            raise RuntimeError("runtime release tree changed outside .next/data or lost a pinned manifest entry")
    elif set(files) != expected_files or links != expected_links:
        raise RuntimeError("installed Web package files or symlinks differ from its exact manifest")
    if any(links.get(name) != target for name, target in expected_links.items()):
        raise RuntimeError("installed Web package symlink target differs from the manifest")
    root = web_root.resolve()
    for relative, digest in value["files"].items():
        path = files[relative]
        if not path.resolve(strict=True).is_relative_to(root) or _sha_file(path) != digest:
            raise RuntimeError(f"installed release file differs from manifest: {relative}")
    for relative, target in value["links"].items():
        path = web_root / relative
        if os.readlink(path) != target:
            raise RuntimeError(f"installed release symlink differs from manifest: {relative}")
    allowed = {"web", "launchers", "artifact-manifest.json", "source-manifest.json"}
    if {entry.name for entry in release_root.iterdir()} != allowed:
        raise RuntimeError("installed release root contains unknown or missing entries")
    if {entry.name for entry in (release_root / "launchers").iterdir()} != {"launch-web.py", "override.conf"}:
        raise RuntimeError("installed launchers directory contains unknown or missing entries")
    return {
        "artifactManifestSha256": _sha_bytes(manifest_raw),
        "sourceManifestSha256": _sha_bytes(source_raw),
        "fileCount": len(files),
        "symlinkCount": len(links),
    }


def prepare() -> dict[str, Any]:
    source_report = verify_source_package()
    if RELEASE_ROOT.exists() or RELEASE_ROOT.is_symlink():
        release_report = _verify_release_at(RELEASE_ROOT, allow_runtime=True)
        return {"status": "already-prepared", "release": str(RELEASE_ROOT), **release_report}
    parent = RELEASE_ROOT.parent
    if not parent.is_dir() or parent.is_symlink():
        raise RuntimeError("fixed release parent must already exist as a real directory")
    stage = parent / f".20261023.prepare-{os.getpid()}"
    if stage.exists() or stage.is_symlink():
        raise RuntimeError("known staging path already exists; preserving it for inspection")
    stage.mkdir(mode=0o755)
    try:
        shutil.copytree(SOURCE_WEB_PACKAGE, stage / "web", symlinks=True)
        _copy_file(LAUNCHER_SOURCE, stage / "launchers/launch-web.py", LAUNCHER_SHA256)
        _copy_file(OVERRIDE_SOURCE, stage / "launchers/override.conf", OVERRIDE_SHA256)
        _copy_file(ARTIFACT_MANIFEST, stage / "artifact-manifest.json", ARTIFACT_MANIFEST_SHA256)
        _copy_file(SOURCE_MANIFEST, stage / "source-manifest.json", SOURCE_MANIFEST_SHA256)
        _verify_release_at(stage)
        _rename_noreplace(stage, RELEASE_ROOT)
        _sync_dir(parent)
    except BaseException:
        # Preserve an incomplete stage for explicit inspection/recovery.
        raise
    release_report = _verify_release_at(RELEASE_ROOT)
    return {"status": "prepared", "release": str(RELEASE_ROOT), **source_report, **release_report}


def audit() -> dict[str, Any]:
    source_report = verify_source_package()
    result: dict[str, Any] = {"status": "PASS", "source": source_report, "release": None}
    if RELEASE_ROOT.exists() or RELEASE_ROOT.is_symlink():
        result["release"] = _verify_release_at(RELEASE_ROOT, allow_runtime=True)
    return result


def _helper():
    global _HELPER
    if _HELPER is not None:
        _HELPER.STATE_PARENT = STATE_PARENT
        _HELPER.LOCK = LOCK
        return _HELPER
    if _sha_file(HELPER_PATH) != HELPER_SHA256:
        raise RuntimeError("pinned protected-directory/lock helper changed")
    spec = importlib.util.spec_from_file_location("pinned_protected_dir_helpers", HELPER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load pinned protected-directory/lock helper")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.STATE_PARENT = STATE_PARENT
    module.LOCK = LOCK
    _HELPER = module
    return module


@contextmanager
def deployment_lock():
    helper = _helper()
    helper.STATE_PARENT = STATE_PARENT
    helper.LOCK = LOCK
    with helper.deployment_lock():
        yield


def _state_ready(create: bool = False) -> None:
    helper = _helper()
    if create:
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not STATE.exists() or STATE.is_symlink():
        if create:
            raise RuntimeError("cannot establish private deployment state")
        return
    helper.protected_private_directory(STATE)
    entries = {item.name for item in STATE.iterdir()}
    if entries - {RECEIPT.name}:
        raise RuntimeError("unknown state files found; preserving them")


def _read_receipt() -> dict[str, Any] | None:
    _state_ready(False)
    if not RECEIPT.exists():
        return None
    raw = _helper().protected_file(RECEIPT)
    try:
        receipt = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("private deployment receipt is invalid JSON") from exc
    if not isinstance(receipt, dict) or receipt.get("schema") != 1 or receipt.get("release") != RELEASE_VERSION:
        raise RuntimeError("private deployment receipt has an unknown schema or release")
    if receipt.get("artifactManifestSha256") != ARTIFACT_MANIFEST_SHA256 or receipt.get("overrideSha256") != OVERRIDE_SHA256:
        raise RuntimeError("private deployment receipt does not match fixed release pins")
    return receipt


def _write_receipt(receipt: dict[str, Any], create_state: bool = False) -> None:
    _state_ready(create=create_state)
    previous = _read_receipt()
    if previous is not None and previous.get("status") not in {"prepared", "applied", "rolled-back"}:
        raise RuntimeError("unknown deployment receipt state; preserving it")
    data = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()
    _helper().atomic_write(RECEIPT, data, mode=0o600)


def _systemctl(args: list[str]) -> str:
    if _SYSTEMCTL is not None:
        return _SYSTEMCTL(args)
    result = subprocess.run(["/usr/bin/systemctl", *args], check=True, text=True, capture_output=True)
    return result.stdout


def unit_properties() -> dict[str, str]:
    args = ["show", SERVICE, "--no-pager", *(f"--property={name}" for name in UNIT_PROPERTIES)]
    result: dict[str, str] = {}
    for line in _systemctl(args).splitlines():
        name, sep, value = line.partition("=")
        if sep:
            result[name] = value
    return result


def _exec_argv(value: str) -> tuple[str, list[str]]:
    raw = value.strip()
    if not (raw.startswith("{") and raw.endswith("}")):
        raise RuntimeError("baby-panel ExecStart metadata is not in the expected systemd form")
    fields: dict[str, str] = {}
    for field in raw[1:-1].split(";"):
        name, sep, content = field.strip().partition("=")
        if sep:
            fields[name] = content.strip()
    try:
        argv = shlex.split(fields["argv[]"])
    except (KeyError, ValueError) as exc:
        raise RuntimeError("baby-panel ExecStart arguments could not be parsed") from exc
    return fields.get("path", ""), argv


def _exec_pre_argv(value: str) -> tuple[str, str] | None:
    if not value.strip():
        return None
    match = re.match(
        r"^\{\s*path=(.*?)\s*;\s*argv\[\]=(.*?)\s*;\s*ignore_errors=",
        value.strip(),
        flags=re.DOTALL,
    )
    if not match:
        raise RuntimeError("baby-panel ExecStartPre metadata is not in the expected systemd form")
    return match.group(1).strip(), match.group(2).strip()


def validate_unit(applied: bool) -> dict[str, str]:
    properties = unit_properties()
    expected = {
        "FragmentPath": UNIT_FRAGMENT,
        "User": "ubuntu",
        "Group": "",
        "WorkingDirectory": UNIT_WORKDIR,
        "Type": "simple",
        "FailureAction": "none",
        "SuccessAction": "none",
        "StartLimitAction": "none",
        "Requires": "-.mount system.slice sysinit.target",
        "Wants": "network-online.target",
        "Conflicts": "shutdown.target",
    }
    for name, value in expected.items():
        actual = properties.get(name, "")
        if name in {"Requires", "Wants"}:
            if set(actual.split()) != set(value.split()):
                raise RuntimeError(f"baby-panel {name} baseline changed")
        elif actual != value:
            raise RuntimeError(f"baby-panel {name} baseline changed")
    for name in (*RELATION_PROPERTIES, *HOOK_PROPERTIES):
        if properties.get(name, ""):
            raise RuntimeError(f"baby-panel has unexpected relationship or restart hook: {name}")
    if applied:
        if properties.get("ExecStartPre", ""):
            raise RuntimeError("legacy baby-panel ExecStartPre must be cleared in the Web-only drop-in")
    elif _exec_pre_argv(properties.get("ExecStartPre", "")) != ("/bin/bash", OLD_EXECSTARTPRE_ARGV):
        raise RuntimeError("baby-panel ExecStartPre baseline changed")
    path, argv = _exec_argv(properties.get("ExecStart", ""))
    launcher = NEW_LAUNCHER if applied else OLD_LAUNCHER
    if path != "/usr/bin/python3" or argv != ["/usr/bin/python3", launcher]:
        raise RuntimeError("baby-panel ExecStart differs from its fixed Web launcher baseline")
    expected_dropins = {str(OLD_DROPIN)} | ({str(NEW_DROPIN)} if applied else set())
    actual_dropins = set(properties.get("DropInPaths", "").split())
    if actual_dropins != expected_dropins:
        raise RuntimeError("baby-panel drop-in set differs from the fixed Web-only baseline")
    return properties


def _unit_dropin_inventory() -> set[str]:
    if UNIT_DIR.is_symlink() or not UNIT_DIR.is_dir():
        raise RuntimeError("baby-panel drop-in directory is missing or unsafe")
    directory_info = UNIT_DIR.lstat()
    if directory_info.st_uid != 0 or directory_info.st_mode & 0o022:
        raise RuntimeError("baby-panel drop-in directory is not root-protected")
    names: set[str] = set()
    for entry in UNIT_DIR.iterdir():
        info = entry.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("unknown non-regular drop-in entry found; preserving it")
        names.add(entry.name)
    return names


def _cleanup_pending_dropin() -> None:
    pending = UNIT_DIR / ".91-unified-settings-20261023.conf.pending"
    if not pending.exists() and not pending.is_symlink():
        return
    info = pending.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or _sha_file(pending) != OVERRIDE_SHA256:
        raise RuntimeError("unknown pending 91 temporary file; preserving it")
    pending.unlink()
    _sync_dropin_dir()


def _verify_dropins(applied: bool) -> None:
    _cleanup_pending_dropin()
    expected = {OLD_DROPIN.name} | ({NEW_DROPIN.name} if applied else set())
    if _unit_dropin_inventory() != expected:
        raise RuntimeError("unknown or missing baby-panel drop-in files; preserving them")
    old_info = OLD_DROPIN.lstat()
    if (not stat.S_ISREG(old_info.st_mode) or old_info.st_uid != 0 or old_info.st_gid != 0
            or stat.S_IMODE(old_info.st_mode) != 0o644 or _sha_file(OLD_DROPIN) != OLD_DROPIN_SHA256):
        raise RuntimeError("existing 90 LLM drop-in changed; refusing to modify the service")
    if applied:
        new_info = NEW_DROPIN.lstat()
        if (not stat.S_ISREG(new_info.st_mode) or new_info.st_uid != 0 or new_info.st_gid != 0
                or stat.S_IMODE(new_info.st_mode) != 0o644 or _sha_file(NEW_DROPIN) != OVERRIDE_SHA256):
            raise RuntimeError("91 unified settings drop-in changed; preserving it")


def _preserved_snapshot() -> dict[str, dict[str, Any]]:
    snapshot: dict[str, dict[str, Any]] = {}
    for unit in PRESERVED_UNITS:
        raw = _systemctl(["show", unit, "--no-pager", "--property=MainPID", "--property=ActiveState"])
        props = {}
        for line in raw.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                props[key] = value
        try:
            pid = int(props.get("MainPID", "0"))
        except ValueError as exc:
            raise RuntimeError(f"invalid MainPID metadata for {unit}") from exc
        if props.get("ActiveState") != "active" or pid <= 0:
            raise RuntimeError(f"preserved service is not active with a MainPID: {unit}")
        snapshot[unit] = {"mainPid": pid, "activeState": "active"}
    return snapshot


def _assert_preserved(expected: dict[str, dict[str, Any]]) -> None:
    actual = _preserved_snapshot()
    if actual != expected:
        raise RuntimeError("main Go API or MCP service PID changed during the Web-only operation")


def _sync_dropin_dir() -> None:
    _sync_dir(UNIT_DIR)


def _publish_dropin() -> None:
    data = _pinned_bytes(RELEASE_OVERRIDE, OVERRIDE_SHA256, "release 91 override")
    if NEW_DROPIN.exists() or NEW_DROPIN.is_symlink():
        if _sha_file(NEW_DROPIN) != OVERRIDE_SHA256:
            raise RuntimeError("91 drop-in already exists with unknown content; preserving it")
        return
    directory_fd = os.open(UNIT_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary = ".91-unified-settings-20261023.conf.pending"
    try:
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=directory_fd)
        except FileExistsError:
            temp_fd = os.open(temporary, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
            try:
                info = os.fstat(temp_fd)
                digest = hashlib.sha256()
                while block := os.read(temp_fd, 65536):
                    digest.update(block)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or digest.hexdigest() != OVERRIDE_SHA256:
                    raise RuntimeError("unknown pending 91 temporary file; preserving it")
            finally:
                os.close(temp_fd)
        else:
            try:
                os.fchown(fd, 0, 0)
                os.fchmod(fd, 0o644)
                with os.fdopen(fd, "wb", closefd=False) as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
            finally:
                os.close(fd)
        os.link(temporary, NEW_DROPIN.name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
        os.fsync(directory_fd)
        os.unlink(temporary, dir_fd=directory_fd)
        os.fsync(directory_fd)
    except FileExistsError as exc:
        raise RuntimeError("91 drop-in appeared concurrently; preserving it") from exc
    finally:
        os.close(directory_fd)
    if _sha_file(NEW_DROPIN) != OVERRIDE_SHA256:
        raise RuntimeError("published 91 drop-in checksum mismatch")


def _remove_dropin() -> bool:
    directory_fd = os.open(UNIT_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            info = os.stat(NEW_DROPIN.name, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or _sha_file(NEW_DROPIN) != OVERRIDE_SHA256:
            raise RuntimeError("91 drop-in no longer matches this release; preserving it")
        os.unlink(NEW_DROPIN.name, dir_fd=directory_fd)
        os.fsync(directory_fd)
        return True
    finally:
        os.close(directory_fd)


def _readiness_check(expected: dict[str, int] | None = None) -> dict[str, int]:
    expected = expected or {"/settings": 200, "/api/ai/preferences": 401}
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    last: dict[str, int] = {}
    while time.monotonic() < deadline:
        statuses: dict[str, int] = {}
        try:
            for route in expected:
                connection = http.client.HTTPConnection(WEB_HOST, WEB_PORT, timeout=2)
                try:
                    connection.request("GET", route, headers={"Connection": "close"})
                    response = connection.getresponse()
                    statuses[route] = response.status
                    response.read(1)
                finally:
                    connection.close()
            last = statuses
            if statuses == expected:
                return statuses
        except OSError:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"loopback Web readiness failed for fixed routes: {last}")


def _receipt_base(preserved: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema": 1,
        "release": RELEASE_VERSION,
        "status": "prepared",
        "phase": "prepared",
        "artifactManifestSha256": ARTIFACT_MANIFEST_SHA256,
        "sourceManifestSha256": SOURCE_MANIFEST_SHA256,
        "launcherSha256": LAUNCHER_SHA256,
        "overrideSha256": OVERRIDE_SHA256,
        "oldDropinSha256": OLD_DROPIN_SHA256,
        "preservedServices": preserved,
        "preparedAt": int(time.time()),
    }


def _apply_transaction() -> dict[str, Any]:
    configured_pins()
    _helper()
    with deployment_lock():
        release_report: dict[str, Any] = {}
        receipt = _read_receipt()
        if receipt and receipt["status"] == "applied":
            # Runtime files may be added under .next/data. All files present
            # in the fixed manifest, including application code, remain hash-checked.
            release_report = _verify_release_at(RELEASE_ROOT, allow_runtime=True)
            _verify_dropins(applied=True)
            validate_unit(applied=True)
            _assert_preserved(receipt["preservedServices"])
            readiness = _readiness_check()
            return {"status": "already-applied", "readiness": readiness, **release_report}
        if receipt and receipt["status"] == "prepared":
            preserved = receipt.get("preservedServices")
            if not isinstance(preserved, dict):
                raise RuntimeError("prepared receipt lacks preserved service snapshot")
            phase = receipt.get("phase")
            if phase in {"prepared", "dropin-installed", "daemon-reloaded"}:
                release_report = _verify_release_at(RELEASE_ROOT)
            elif phase in {"restart-requested", "service-restarted", "verified"}:
                release_report = _verify_release_at(RELEASE_ROOT, allow_runtime=True)
            else:
                raise RuntimeError("prepared receipt has an unknown recovery phase")
            _assert_preserved(preserved)
            if NEW_DROPIN.exists() or NEW_DROPIN.is_symlink():
                _verify_dropins(applied=True)
            else:
                _verify_dropins(applied=False)
                validate_unit(applied=False)
                _publish_dropin()
                receipt["phase"] = "dropin-installed"
                _write_receipt(receipt)
        else:
            release_report = _verify_release_at(RELEASE_ROOT)
            _verify_dropins(applied=False)
            validate_unit(applied=False)
            preserved = _preserved_snapshot()
            receipt = _receipt_base(preserved)
            _write_receipt(receipt, create_state=True)
            _publish_dropin()
            receipt["phase"] = "dropin-installed"
            _write_receipt(receipt)
        _systemctl(["daemon-reload"])
        receipt["phase"] = "daemon-reloaded"
        _write_receipt(receipt)
        _verify_dropins(applied=True)
        validate_unit(applied=True)
        receipt["phase"] = "restart-requested"
        _write_receipt(receipt)
        _systemctl(["restart", SERVICE])
        receipt["phase"] = "service-restarted"
        _write_receipt(receipt)
        _assert_preserved(preserved)
        readiness = _readiness_check()
        receipt["status"] = "applied"
        receipt["phase"] = "verified"
        receipt["readiness"] = readiness
        receipt["appliedAt"] = int(time.time())
        _write_receipt(receipt)
        return {"status": "applied", "readiness": readiness, **release_report}


def apply() -> dict[str, Any]:
    if os.geteuid() != 0:
        raise RuntimeError("apply requires root")
    try:
        return _apply_transaction()
    except Exception as failure:
        if not STATE.exists() and not STATE.is_symlink():
            raise
        try:
            with deployment_lock():
                receipt = _read_receipt()
                if receipt is None or receipt.get("status") not in {"prepared", "applied"}:
                    recovery = None
                else:
                    recovery = _rollback_locked(receipt)
        except Exception as rollback_failure:
            raise RuntimeError(
                f"apply failed ({failure}); automatic rollback failed ({rollback_failure})"
            ) from failure
        if recovery is not None:
            raise RuntimeError(
                f"apply failed ({failure}); automatic rollback completed ({recovery['status']})"
            ) from failure
        raise


def _preserved_snapshot_best_effort() -> dict[str, dict[str, Any]] | None:
    snapshot: dict[str, dict[str, Any]] = {}
    try:
        for unit in PRESERVED_UNITS:
            raw = _systemctl(["show", unit, "--no-pager", "--property=MainPID", "--property=ActiveState"])
            props = dict(line.partition("=")[::2] for line in raw.splitlines() if "=" in line)
            snapshot[unit] = {
                "mainPid": int(props.get("MainPID", "0")),
                "activeState": props.get("ActiveState", "unknown"),
            }
        return snapshot
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _rollback_locked(receipt: dict[str, Any]) -> dict[str, Any]:
    if receipt["status"] == "rolled-back":
        _verify_dropins(applied=False)
        validate_unit(applied=False)
        return {"status": "already-rolled-back"}
    if not isinstance(receipt.get("preservedServices"), dict):
        raise RuntimeError("deployment receipt lacks preserved service snapshot")
    # PID drift in unrelated services is recorded, never allowed to block the
    # restoration of baby-panel or trigger a restart of those services.
    before = _preserved_snapshot_best_effort()
    has_91 = NEW_DROPIN.exists() or NEW_DROPIN.is_symlink()
    if has_91:
        _verify_dropins(applied=True)
    else:
        _verify_dropins(applied=False)
    restart_needed = has_91 or receipt.get("phase") in {"daemon-reloaded", "service-restarted", "verified"}
    if has_91:
        _remove_dropin()
    _systemctl(["daemon-reload"])
    validate_unit(applied=False)
    readiness = None
    if restart_needed:
        _systemctl(["restart", SERVICE])
        readiness = _readiness_check({"/": 200, "/api/ai/preferences": 401})
    after = _preserved_snapshot_best_effort()
    preserved_unchanged = (
        before is not None and after is not None and before == after
        and after == receipt["preservedServices"]
    )
    receipt["status"] = "rolled-back"
    receipt["phase"] = "restored"
    receipt["rollbackReadiness"] = readiness
    receipt["preservedServicesUnchangedOnRollback"] = preserved_unchanged
    receipt["rolledBackAt"] = int(time.time())
    _write_receipt(receipt)
    return {
        "status": "rolled-back",
        "babyPanelRestarted": restart_needed,
        "readiness": readiness,
        "preservedServicesUnchanged": preserved_unchanged,
    }


def rollback() -> dict[str, Any]:
    if os.geteuid() != 0:
        raise RuntimeError("rollback requires root")
    configured_pins()
    _helper()
    with deployment_lock():
        receipt = _read_receipt()
        if receipt is None:
            raise RuntimeError("no private receipt exists; refusing to alter systemd")
        return _rollback_locked(receipt)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("audit", "prepare", "apply", "rollback"))
    args = parser.parse_args(argv)
    try:
        result = {
            "audit": audit,
            "prepare": prepare,
            "apply": apply,
            "rollback": rollback,
        }[args.action]()
    except Exception as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
