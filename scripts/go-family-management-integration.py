#!/usr/bin/env python3
"""Exercise the Go family HTTP API on disposable, migrated PostgreSQL and Redis."""
import argparse
import importlib.util
from pathlib import Path
import secrets
import signal


spec = importlib.util.spec_from_file_location("test_go", Path(__file__).with_name("go-integration.py"))
tools = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tools)


class FamilyEnvironment(tools.OwnedEnvironment):
    def container(self, image, args, command=None):
        images = {"postgres:18": "postgres:18.6-bookworm", "redis:8": "redis:7"}
        return super().container(images[image], args, command)


def exercise(base, seed):
    families = "/api/v1/families"

    def call(token, method, path, status=200, body=None):
        result = tools.expect(base, method, path, status, body=body, token=token)
        return result["data"] if status < 400 else result["error"]["code"]

    def register(label):
        name = "test_" + label
        data = call(None, "POST", "/api/v1/auth/register", 201, {
            "username": name + "_" + seed, "displayName": name,
            "password": "test_" + secrets.token_hex(12), "deviceLabel": "test_web",
        })
        token, uid = data["accessToken"], data["user"]["id"]
        default, = call(token, "GET", families)
        assert default["name"] == name + "的家庭"
        path = families + "/" + default["id"]
        member, = call(token, "GET", path + "/members")
        assert member["userId"] == uid and member["role"] == "admin"
        assert call(token, "GET", path + "/babies") == []
        return token, uid, path

    def join(admin, user, path):
        invite = call(admin, "POST", path + "/invites", 201, {"expiresInDays": 1})
        body = {"inviteCode": invite["inviteCode"]}
        result = call(user, "POST", families + "/join", body=body)
        assert families + "/" + result["family"]["id"] == path
        assert result["role"] == "member"
        assert call(user, "POST", families + "/join", 404, body) == "INVITE_NOT_FOUND"

    owner, uid, first = register("owner")
    peer, pid, second = register("peer")
    assert first != second
    call(peer, "GET", first + "/members", 403)
    call(peer, "PATCH", first, 404, {"name": "test_wrong"})
    call(peer, "DELETE", first + "/members/" + uid, 403)
    print("PASS registration creates separate families with admin and no babies")

    me, other = first + "/members/" + uid, first + "/members/" + pid
    join(owner, peer, first)
    call(peer, "PATCH", first, 403, {"name": "test_denied"})
    call(peer, "PATCH", other, 403, {"role": "admin"})
    call(peer, "DELETE", me, 403)
    call(owner, "PATCH", other, 400, {"role": "viewer"})
    assert call(owner, "PATCH", me, 409, {"role": "member"}) == "LAST_FAMILY_ADMIN_PROTECTION"
    assert call(owner, "DELETE", me, 409) == "LAST_FAMILY_ADMIN_PROTECTION"
    call(owner, "PATCH", other, body={"role": "admin"})
    call(peer, "PATCH", me, body={"role": "member"})
    call(owner, "DELETE", me)
    assert call(owner, "GET", families) == []
    print("PASS invitation, role changes, last admin protection, exit to zero families")

    family = call(owner, "POST", families, 201, {"name": "test_new"})
    path = families + "/" + family["id"]
    admin, = call(owner, "GET", path + "/members")
    assert admin["userId"] == uid and admin["role"] == "admin"
    call(owner, "PATCH", path, body={"name": "test_renamed"})
    current, = call(owner, "GET", families)
    assert current["name"] == "test_renamed" and current["id"] == family["id"]
    print("PASS create family from zero and rename")

    baby = call(owner, "POST", path + "/babies", 201, {
        "name": "test_baby", "birthDate": "2026-01-02", "gender": "girl",
    })
    profile = "/api/v1/babies/" + baby["id"]
    join(owner, peer, path)
    me, other = path + "/members/" + uid, path + "/members/" + pid
    call(owner, "PATCH", other, body={"role": "admin"})
    assert call(peer, "GET", path + "/babies") == []
    call(peer, "GET", profile, 404)
    assert call(peer, "DELETE", me, 409) == "LAST_BABY_ADMIN_PROTECTION"
    assert call(owner, "DELETE", me, 409) == "LAST_BABY_ADMIN_PROTECTION"
    call(owner, "POST", profile + "/members", 201, {"userId": pid, "role": "member"})
    call(peer, "GET", profile)
    call(owner, "DELETE", other)
    call(peer, "GET", profile, 404)
    call(peer, "GET", path + "/members", 403)
    assert {families + "/" + f["id"] for f in call(peer, "GET", families)} == {first, second}
    join(owner, peer, path)
    assert call(peer, "GET", path + "/babies") == []
    call(peer, "DELETE", other)
    print("PASS baby access isolation, last baby admin, removal, rejoin and self-exit")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    binary = parser.parse_args().binary
    if not binary.is_file():
        parser.error("build ./cmd/growdesk-api first")

    def interrupted(signum, frame):
        raise KeyboardInterrupt(f"signal {signum}")

    signal.signal(signal.SIGTERM, interrupted)
    owned = FamilyEnvironment()
    try:
        owned.start()
        exercise(owned.serve(binary), owned.owner)
    finally:
        owned.close()
        if owned.run(["docker", "ps", "-aq", "--filter", "label=growdesk.test.owner=" + owned.owner]):
            raise RuntimeError("test containers were not removed")


if __name__ == "__main__":
    main()
