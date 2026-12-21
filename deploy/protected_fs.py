"""Protected root-private directory, atomic write, and deployment lock helpers."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat
import tempfile

STATE_PARENT = Path("/var/lib/growdesk-deploy")
LOCK = STATE_PARENT / "install.lock"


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


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    protected_directory(path.parent)
    descriptor, name = tempfile.mkstemp(prefix=".growdesk-deploy-", dir=path.parent)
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
