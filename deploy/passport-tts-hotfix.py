#!/usr/bin/env python3
"""Apply the reviewed renderer and private Passport access log, without API restart.

Only the exact audited files/hashes are supported. Default is a read-only plan.
Production secrets and database connections are never read by this installer.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RENDERER = Path("/srv/growdesk-tts/synthesize.py")
NGINX = Path("/etc/sing-box/nginx.d/growdesk.conf")
FORMAT = Path("/etc/sing-box/nginx.d/00-growdesk-passport-log.conf")
ROTATE = Path("/etc/logrotate.d/growdesk-passport")
LOGDIR = Path("/var/log/growdesk-passport")
STATE_PARENT = Path("/var/lib/growdesk-passport")
STATE = STATE_PARENT / "tts-hotfix-20261023"
SOURCE = ROOT / "evidence/tasks/PASSPORT_TTS_FIX_20261023/synthesize.py"
FORMAT_SOURCE = ROOT / "deploy/nginx/growdesk-passport-log-format.conf"
OLD_RENDERER = "2d9431ff06a61ebf85eb4d85ab9cf3a44b656341895a22fe6cf307e6c7fa62a5"
NEW_RENDERER = "dbe56d3094a9ef2e1334e59e8af0a2e5270dea30d67e49e1ac29936226027a65"
OLD_NGINX = "7ca77ec2dbc61521cd8042ab2aaa50952f0fd6f88f5717c9b42cbb5df3bce7e8"
FORMAT_SHA = "fa1e9c02ddf2350ce5ad30135dae0cdcdfaebe6ca7eec6ac7463d856a4f4039d"
API = Path("/home/ubuntu/growdesk/bin/growdesk-api")
API_SHA = "f0bf9f85bc7e347a2aca6024bbbc846bdbe9d43c5cb710e9092e2a466c802462"
ROTATION = b"""/var/log/growdesk-passport/access.jsonl {
    daily
    maxsize 5M
    rotate 7
    compress
    missingok
    notifempty
    copytruncate
    su root root
}
"""


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def protected_file(path: Path) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise RuntimeError(f"unprotected install target: {path}")
    return path.read_bytes()


def protected_directory(path: Path) -> None:
    for current in (path, *path.parents):
        info = current.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError(f"unprotected install directory: {current}")


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextmanager
def deployment_lock():
    if os.geteuid() != 0:
        raise RuntimeError("system changes require root")
    protected_directory(STATE_PARENT.parent)
    STATE_PARENT.mkdir(mode=0o700, exist_ok=True)
    protected_directory(STATE_PARENT)
    descriptor = os.open(STATE_PARENT / "install.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise RuntimeError("unprotected deployment lock")
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def master_pid() -> int:
    result = subprocess.run(["pgrep", "-x", "nginx"], capture_output=True, text=True, check=True)
    wanted = "nginx: master process /usr/sbin/nginx -c /etc/sing-box/nginx.conf"
    matches = []
    for pid in result.stdout.split():
        try:
            command = (Path("/proc") / pid / "cmdline").read_bytes().replace(b"\0", b" ").decode().strip()
        except FileNotFoundError:
            continue
        if command == wanted:
            matches.append(int(pid))
    if len(matches) != 1:
        raise RuntimeError("exactly one audited sing-box nginx master is required")
    return matches[0]


def atomic_write(path: Path, data: bytes, mode: int = 0o644) -> None:
    protected_directory(path.parent)
    descriptor, name = tempfile.mkstemp(prefix=".passport-hotfix-", dir=path.parent)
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


def current_hash(path: Path) -> str | None:
    try:
        return sha(protected_file(path))
    except FileNotFoundError:
        return None


def compare_and_write(path: Path, data: bytes, expected: str | None) -> None:
    if current_hash(path) != expected:
        raise RuntimeError(f"concurrent target change detected: {path}")
    atomic_write(path, data)


def nginx_test() -> None:
    subprocess.run(["/usr/sbin/nginx", "-t", "-c", "/etc/sing-box/nginx.conf"], check=True)


def plan() -> dict:
    old_renderer, old_nginx = protected_file(RENDERER), protected_file(NGINX)
    new_renderer, log_format = SOURCE.read_bytes(), FORMAT_SOURCE.read_bytes()
    if sha(old_renderer) != OLD_RENDERER or sha(new_renderer) != NEW_RENDERER or sha(old_nginx) != OLD_NGINX or sha(log_format) != FORMAT_SHA:
        raise RuntimeError("renderer or nginx changed since review; refusing to overwrite")
    if old_renderer.count(b"num_threads=1,") != 1 or old_renderer.replace(b"num_threads=1,", b"num_threads=4,") != new_renderer:
        raise RuntimeError("renderer change exceeds the reviewed one-setting optimization")
    if sha(API.read_bytes()) != API_SHA:
        raise RuntimeError("main API changed since review; recheck the release before installing")
    for new_path in [FORMAT, ROTATE, STATE]:
        if new_path.exists() or new_path.is_symlink():
            raise RuntimeError(f"new install target already exists: {new_path}")
    anchor = b"    location = /api/v1/passport/ws {\n"
    if old_nginx.count(anchor) != 1:
        raise RuntimeError("Passport exact location missing or duplicated")
    log_line = f"        access_log {LOGDIR}/access.jsonl growdesk_passport_diag;\n".encode()
    new_nginx = old_nginx.replace(anchor, anchor + log_line, 1)
    return {"oldRenderer": old_renderer, "oldNginx": old_nginx, "newRenderer": new_renderer,
            "newNginx": new_nginx, "format": log_format, "masterPid": master_pid()}


def apply(change: dict) -> None:
    if os.geteuid() != 0:
        raise RuntimeError("applying the reviewed system files requires root")
    # Re-read every source and target inside the deployment lock before writes.
    change = plan()
    STATE.mkdir(mode=0o700)
    protected_directory(STATE)
    sync_directory(STATE.parent)
    atomic_write(STATE / "synthesize.py.before", change["oldRenderer"], 0o600)
    atomic_write(STATE / "growdesk.conf.before", change["oldNginx"], 0o600)
    protected_directory(LOGDIR.parent)
    if LOGDIR.exists() or LOGDIR.is_symlink():
        info = LOGDIR.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise RuntimeError("existing Passport log directory is not private and root-owned")
    else:
        LOGDIR.mkdir(mode=0o700)
        sync_directory(LOGDIR.parent)
    receipt = {"rendererBefore": OLD_RENDERER, "rendererAfter": NEW_RENDERER,
               "nginxBefore": OLD_NGINX, "nginxAfter": sha(change["newNginx"]),
               "formatSha256": sha(change["format"]), "rotationSha256": sha(ROTATION),
               "apiSha256": API_SHA, "apiRestarted": False, "state": "prepared"}
    # The journal and backups are durable before the first live-file mutation.
    atomic_write(STATE / "receipt.json", (json.dumps(receipt, indent=2) + "\n").encode(), 0o600)
    try:
        if sha(API.read_bytes()) != API_SHA:
            raise RuntimeError("API changed before installation")
        compare_and_write(FORMAT, change["format"], None)
        compare_and_write(ROTATE, ROTATION, None)
        compare_and_write(NGINX, change["newNginx"], OLD_NGINX)
        nginx_test()
        compare_and_write(RENDERER, change["newRenderer"], OLD_RENDERER)
        if sha(API.read_bytes()) != API_SHA:
            raise RuntimeError("API changed before reload")
        # Resolve the exact master again immediately before the graceful reload.
        os.kill(master_pid(), signal.SIGHUP)
        receipt["state"] = "applied"
        atomic_write(STATE / "receipt.json", (json.dumps(receipt, indent=2) + "\n").encode(), 0o600)
    except BaseException:
        # Restores only known old/new states; unknown concurrent edits survive.
        rollback()
        raise
    print(json.dumps({"applied": True, **receipt}))


def rollback() -> None:
    if os.geteuid() != 0:
        raise RuntimeError("rollback requires root")
    protected_directory(STATE)
    receipt = json.loads(protected_file(STATE / "receipt.json"))
    targets = [(RENDERER, receipt["rendererBefore"], receipt["rendererAfter"]),
               (NGINX, receipt["nginxBefore"], receipt["nginxAfter"]),
               (FORMAT, None, receipt["formatSha256"]), (ROTATE, None, receipt["rotationSha256"])]
    # Validate all targets before changing any; also recovers prepared/partial installs.
    for path, old, new in targets:
        if current_hash(path) not in (old, new):
            raise RuntimeError(f"post-install change detected; refusing to overwrite {path}")
    renderer, nginx = protected_file(STATE / "synthesize.py.before"), protected_file(STATE / "growdesk.conf.before")
    if sha(renderer) != OLD_RENDERER or sha(nginx) != OLD_NGINX:
        raise RuntimeError("rollback backup hash mismatch")
    if current_hash(RENDERER) == receipt["rendererAfter"]:
        compare_and_write(RENDERER, renderer, receipt["rendererAfter"])
    if current_hash(NGINX) == receipt["nginxAfter"]:
        compare_and_write(NGINX, nginx, receipt["nginxAfter"])
    for path, _, new in targets[2:]:
        if current_hash(path) == new:
            path.unlink()
            sync_directory(path.parent)
    nginx_test()
    os.kill(master_pid(), signal.SIGHUP)
    receipt["state"] = "rolled_back"
    atomic_write(STATE / "receipt.json", (json.dumps(receipt, indent=2) + "\n").encode(), 0o600)
    print(json.dumps({"rolledBack": True, "apiRestarted": False}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    if args.rollback:
        with deployment_lock():
            rollback()
        return
    change = plan()
    if args.apply:
        with deployment_lock():
            apply(change)
    else:
        print(json.dumps({"mode": "plan", "rendererBefore": OLD_RENDERER, "rendererAfter": NEW_RENDERER,
                          "nginxBefore": OLD_NGINX, "nginxAfter": sha(change["newNginx"]),
                          "formatSha256": FORMAT_SHA, "stateDirectory": str(STATE),
                          "apiSha256": API_SHA, "mainApiReplacement": False, "apiRestartRequired": False}))


if __name__ == "__main__":
    main()
