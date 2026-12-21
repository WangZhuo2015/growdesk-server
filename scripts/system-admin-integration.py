#!/usr/bin/env python3
"""Run the same system-role boundaries through real Go and TypeScript HTTP servers."""
import json
import os
from pathlib import Path
import runpy
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
family = runpy.run_path(str(ROOT / "scripts/go-family-management-integration.py"))
tools = family["tools"]


def designate(source, dest, username):
    # Use a unique test_ principal without extending the deployed policy's allowlist.
    original = source.read_text()
    assert username.startswith("test_") and original.count('"wangzhuo"') == 1
    dest.write_text(original.replace('"wangzhuo"', json.dumps(username)))


def launch_ts(owned, work, username):
    source = ROOT / "apps/api/src"
    shutil.copytree(source, work / "src")
    shutil.copy2(ROOT / "apps/api/package.json", work / "package.json")
    (work / "node_modules").symlink_to(ROOT / "node_modules", target_is_directory=True)
    designate(source / "system-role.ts", work / "src/system-role.ts", username)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert port not in (3080, 3081, 3088, 3089, 3091, 3092)
    env = {**owned.env, "NODE_ENV": "test", "PORT": str(port),
           "S3_BUCKET": "test-unused", "S3_REGION": "us-east-1", "S3_ENDPOINT": "http://127.0.0.1:1",
           "AWS_ACCESS_KEY_ID": "test_unused", "AWS_SECRET_ACCESS_KEY": "test_unused",
           "AWS_EC2_METADATA_DISABLED": "true", "TSX_TSCONFIG_PATH": str(ROOT / "tsconfig.backend.json")}
    proc = subprocess.Popen(["node", "--import", "tsx", "src/server.ts"], cwd=work, env=env,
                            stdout=subprocess.DEVNULL)
    owned.processes.append(proc)
    base = f"http://127.0.0.1:{port}"
    for _ in range(400):
        if proc.poll() is not None:
            raise RuntimeError("TypeScript server exited")
        try:
            if tools.http(base, "GET", "/health/live")[0] == 200:
                return base
        except OSError:
            pass
        time.sleep(.1)
    raise RuntimeError("TypeScript server startup timed out")


def exercise(base, system_name, go):
    def call(token, method, path, status=200, body=None):
        value = tools.expect(base, method, "/api/v1" + path, status, body, token)
        if status == 403:
            assert value["error"]["code"] == "FORBIDDEN"
        return value.get("data")

    def register(name):
        data = call(None, "POST", "/auth/register", 201, {
            "username": name, "password": "test_" + secrets.token_hex(12),
            "displayName": name, "deviceLabel": "test_device"})
        return data["accessToken"], data["user"]["id"]

    system, uid = register(system_name)
    admin, _ = register("test_admin_" + secrets.token_hex(8))
    model = dict(feature="chat", source="api", profileId="test_profile", modelId="test_model")
    call(admin, "PUT", "/web/ai/preferences", 403, model)
    call(system, "PUT", "/web/ai/preferences", 200, model)
    target = "/families/" + call(admin, "POST", "/families", 201, {"name": "test_family"})["id"]
    child = "/babies/" + call(admin, "POST", target + "/babies", 201, {
        "name": "test_baby", "birthDate": "2026-01-02", "gender": "girl"})["id"]
    assert not any("/families/" + item["id"] == target for item in call(system, "GET", "/families"))
    call(system, "GET", child, 404)
    invite = call(admin, "POST", target + "/invites", 201, {"expiresInDays": 1})
    call(system, "POST", "/families/join", body={"inviteCode": invite["inviteCode"]})
    assert call(system, "GET", target + "/babies") == []
    family_member = target + "/members/" + uid
    baby_member = child + "/members/" + uid
    call(admin, "PATCH", family_member, 403, {"role": "admin"})
    call(admin, "DELETE", family_member, 403)
    if go:
        call(admin, "POST", "/auth/password/admin-reset", 403,
             {"targetUserId": uid, "newPassword": "test_" + secrets.token_hex(8)})
    grant = {"userId": uid, "role": "member"}
    call(admin, "POST", child + "/members", 201, grant)
    call(admin, "POST", child + "/members", 403, {**grant, "role": "viewer"})
    call(admin, "DELETE", baby_member, 403)
    call(system, "GET", child)
    call(system, "DELETE", baby_member)
    call(system, "GET", child, 404)
    call(admin, "POST", child + "/members", 201, grant)
    call(system, "DELETE", family_member)
    call(system, "GET", child, 404)
    personal = "/families/" + call(system, "POST", "/families", 201, {"name": "test_personal"})["id"]
    baby = "/babies/" + call(system, "POST", personal + "/babies", 201, {
        "name": "test_personal_baby", "birthDate": "2026-01-02", "gender": "girl"})["id"]
    call(system, "DELETE", personal + "/members/" + uid, 409)
    call(system, "POST", baby + "/members", 409, grant)
    call(system, "DELETE", baby + "/members/" + uid, 409)
    print("PASS protected memberships, scoped access, self-exit and last admins:", "Go" if go else "TS")


def main():
    owned = family["FamilyEnvironment"]()

    def interrupted(signum, frame):
        raise KeyboardInterrupt(f"signal {signum}")

    signal.signal(signal.SIGTERM, interrupted)
    try:
        with tempfile.TemporaryDirectory(prefix="test_system_admin_") as d:
            work = Path(d)
            go_name, ts_name = "test_go_" + owned.owner, "test_ts_" + owned.owner
            source = ROOT / "internal/backend/system_role.go"
            dest = work / source.name
            designate(source, dest, go_name)
            overlay = work / "overlay.json"
            overlay.write_text(json.dumps({"Replace": {str(source): str(dest)}}))
            binary = work / "api"
            subprocess.run(["go", "build", "-overlay", str(overlay), "-o", str(binary), "./cmd/growdesk-api"],
                           cwd=ROOT, env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "GOPROXY": "off"},
                           check=True)
            owned.start()
            url = urlparse(owned.env["DATABASE_URL"])
            assert url.scheme == "postgresql" and url.hostname == "127.0.0.1" and url.port != 5432
            assert url.username == owned.role and url.path == "/" + owned.database and owned.role.startswith("test_")
            owned.sql((ROOT / "native/migrations/0004_family_notifications.sql").read_text())
            exercise(owned.serve(binary), go_name, True)
            exercise(launch_ts(owned, work, ts_name), ts_name, False)
    finally:
        owned.close()
        if owned.run(["docker", "ps", "-aq", "--filter", "label=growdesk.test.owner=" + owned.owner]):
            raise RuntimeError("test containers were not removed")


if __name__ == "__main__":
    main()
