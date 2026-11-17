#!/usr/bin/env python3
"""Run only the four DB-backed Passport regressions on owned local services."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CANDIDATE = Path("/tmp/growdesk-passport-hotfix-0dwon0h6")
DEFAULT_GO = Path(
    "/home/ubuntu/go/pkg/mod/golang.org/toolchain@v0.0.1-go1.27.0.linux-arm64/bin/go"
)
TESTS = (
    "TestPassportFoodCatalogContextIntegration",
    "TestPassportConfirmedRecordsIntegration",
    "TestPassportConfirmationRevocationIntegration",
    "TestPassportShortTurnWebSocketIntegration",
)
TEST_RE = "^(" + "|".join(TESTS) + ")$"


def load_owned_environment(candidate: Path):
    helper_path = ROOT / "scripts" / "go-integration.py"
    spec = importlib.util.spec_from_file_location("growdesk_go_integration", helper_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load the repository-owned integration helper")
    module = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(module)
    # The helper applies Prisma migrations relative to ROOT. Point it at this
    # exact, read-only candidate so dirty workspace migrations cannot leak in.
    module.ROOT = candidate
    return module.OwnedEnvironment


def safe_base_environment(home: Path, cache: Path) -> dict[str, str]:
    """Build a minimal env with local Docker defaults and offline Go settings."""
    path = os.environ.get("PATH", "/usr/bin:/bin")
    return {
        "PATH": path,
        "HOME": str(home),
        "TMPDIR": str(home),
        "DOCKER_CONFIG": str(home / ".docker"),
        "GOTOOLCHAIN": "local",
        "GOENV": "off",
        "GOPROXY": "off",
        "GOSUMDB": "off",
        "GOCACHE": str(cache),
        "GOMODCACHE": "/home/ubuntu/go/pkg/mod",
        "GOPATH": "/home/ubuntu/go",
        "GOVCS": "*:off",
    }


def verify_owned_database(owned, raw_url: str) -> tuple[int, str, str]:
    parsed = urlparse(raw_url)
    database = parsed.path.removeprefix("/")
    role = parsed.username or ""
    port = parsed.port or 5432
    if (
        parsed.scheme != "postgresql"
        or parsed.hostname != "127.0.0.1"
        or port == 5432
        or database != owned.database
        or role != owned.role
        or not re.fullmatch(r"test_[a-z0-9_]+", database)
        or not re.fullmatch(r"test_[a-z0-9_]+", role)
        or parsed.query != "sslmode=disable"
    ):
        raise RuntimeError("refusing Passport tests without the exact owned loopback database allowlist")
    current = owned.sql(
        "SELECT current_database(),current_user,rolsuper,"
        "pg_get_userbyid(datdba) FROM pg_database "
        "JOIN pg_roles ON rolname=current_user WHERE datname=current_database();"
    )
    if current != f"{database}|{role}|f|{role}":
        raise RuntimeError("owned PostgreSQL role/database ownership guard failed")
    return port, database, role


def apply_native_migrations(owned, candidate: Path) -> int:
    migration_dir = candidate / "native" / "migrations"
    migrations = sorted(migration_dir.glob("*.sql"))
    if not any(path.name == "0003_passport.sql" for path in migrations):
        raise RuntimeError("candidate is missing the Passport schema migration")
    for migration in migrations:
        owned.sql(migration.read_text(encoding="utf-8"))
    return len(migrations)


def summarize_go_json(stdout: str) -> tuple[list[dict[str, str]], int, int, int]:
    events: list[dict[str, str]] = []
    counts = {"pass": 0, "fail": 0, "skip": 0}
    top_level_pass = 0
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        action, test = event.get("Action"), event.get("Test")
        if action not in counts or not isinstance(test, str):
            continue
        counts[action] += 1
        events.append({"test": test, "action": action})
        if action == "pass" and "/" not in test and test in TESTS:
            top_level_pass += 1
    return events, top_level_pass, counts["fail"], counts["skip"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", type=Path, default=DEFAULT_CANDIDATE)
    parser.add_argument("--go", type=Path, default=DEFAULT_GO)
    parser.add_argument(
        "--evidence",
        type=Path,
        default=ROOT / "evidence/tasks/PASSPORT_TTS_FIX_20261023/passport-owned-pg-integration.json",
    )
    args = parser.parse_args()
    candidate = args.candidate.resolve(strict=True)
    go_binary = args.go.resolve(strict=True)
    if not candidate.is_dir() or not (candidate / "go.mod").is_file():
        raise SystemExit("candidate must be an existing Go source tree")
    if not str(candidate).startswith("/tmp/"):
        raise SystemExit("refusing to run outside the authorized /tmp candidate")
    if not os.access(go_binary, os.X_OK):
        raise SystemExit("cached Go binary is not executable")
    docker = shutil.which("docker")
    if docker is None:
        raise SystemExit("docker is required for the owned PG18/Redis8 environment")

    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="passport-owned-integration-") as temp_name:
        private_home = Path(temp_name)
        (private_home / ".docker").mkdir(mode=0o700)
        cache = private_home / "go-cache"
        cache.mkdir(mode=0o700)
        base_env = safe_base_environment(private_home, cache)
        owned_type = load_owned_environment(candidate)
        owned = owned_type()
        # The helper ordinarily preserves unrelated caller environment. For
        # this run, Docker and Go receive only this explicit, non-secret base.
        owned.env.clear()
        owned.env.update(base_env)
        result: dict[str, object] = {
            "status": "FAILED",
            "candidate": str(candidate),
            "go_version": None,
            "services": {"postgres": "postgres:18", "redis": "redis:8"},
            "database_guard": {
                "host": "127.0.0.1",
                "database_prefix": "test_",
                "role_prefix": "test_",
                "database_and_role_match_owned_environment": True,
                "non_default_port": True,
                "database_owner_role_is_non_superuser": True,
            },
            "migrations": {"prisma": None, "native": None},
            "tests_requested": list(TESTS),
            "test_events": [],
            "top_level_pass": 0,
            "fail_events": 0,
            "skip_events": 0,
            "external_provider_calls": False,
        }
        try:
            version = subprocess.run(
                [str(go_binary), "version"],
                cwd=candidate,
                env=base_env,
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip()
            if "go1.27.0" not in version:
                raise RuntimeError("cached Go compiler is not Go 1.27.0")
            result["go_version"] = version
            owned.start()
            pg_port, database, role = verify_owned_database(owned, owned.env["DATABASE_URL"])
            # Fail closed if the helper ever stops creating both exact local
            # images with a per-run owner label.
            if len(owned.containers) != 2:
                raise RuntimeError("owned helper did not create exactly PostgreSQL and Redis")
            for cid in owned.containers:
                info = json.loads(owned.run([docker, "inspect", cid]))[0]
                image = info["Config"].get("Image")
                label = info["Config"].get("Labels", {}).get("growdesk.test.owner")
                if image not in ("postgres:18", "redis:8") or label != owned.owner:
                    raise RuntimeError("owned container image/owner label verification failed")
            result["database_guard"] = {
                **result["database_guard"],
                "database_and_role_exact_match": True,
                "port_non_default": pg_port != 5432,
            }
            prisma_count = sum(1 for _ in (candidate / "prisma/migrations").glob("*/migration.sql"))
            if prisma_count == 0:
                raise RuntimeError("candidate has no tracked Prisma migrations")
            native_count = apply_native_migrations(owned, candidate)
            result["migrations"] = {"prisma": prisma_count, "native": native_count}

            database_url = owned.env["DATABASE_URL"]
            test_env = {
                **owned.env,
                "TEST_PASSPORT_DATABASE_URL": database_url,
                "PASSPORT_REQUIRE_INTEGRATION": "1",
                "GROWDESK_ENV": "test",
            }
            command = [
                str(go_binary),
                "test",
                "-mod=readonly",
                "-buildvcs=false",
                "-json",
                "-count=1",
                "-timeout=5m",
                f"-run={TEST_RE}",
                "./internal/backend",
            ]
            completed = subprocess.run(
                command,
                cwd=candidate,
                env=test_env,
                text=True,
                capture_output=True,
                check=False,
            )
            events, top_pass, fail_count, skip_count = summarize_go_json(completed.stdout)
            result["test_events"] = events
            result["top_level_pass"] = top_pass
            result["fail_events"] = fail_count
            result["skip_events"] = skip_count
            result["status"] = "PASS" if completed.returncode == 0 and top_pass == len(TESTS) and not fail_count and not skip_count else "FAILED"
            if result["status"] != "PASS":
                # Keep diagnostics limited to Go test output; never emit the
                # in-memory environment or a connection URL.
                result["diagnostic"] = (completed.stderr or completed.stdout)[-4000:]
            args.evidence.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
            print(f"{result['status']}: {top_pass}/{len(TESTS)} Passport database suites; evidence={args.evidence}")
            return 0 if result["status"] == "PASS" else 1
        except Exception as exc:
            result["diagnostic"] = f"{type(exc).__name__}: {exc}"
            args.evidence.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
            print(f"FAILED: {type(exc).__name__}: {exc}")
            return 1
        finally:
            owned.close()


if __name__ == "__main__":
    raise SystemExit(main())
