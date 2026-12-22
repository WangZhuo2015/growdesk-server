"""Verify sleep windows using disposable native API, PostgreSQL and Redis."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import runpy
import secrets

if not __debug__:
    raise RuntimeError("Tests require assertions")
fixture = runpy.run_path(str(Path(__file__).with_name("go-family-management-integration.py")))
tools = fixture["tools"]


def exercise(base):
    name = "test_sleep_" + secrets.token_hex(6)
    token = tools.expect(base, "POST", "/api/v1/auth/register", 201, {
        "username": name, "displayName": name, "password": "test_" + secrets.token_hex(12),
        "deviceLabel": "test_sleep",
    })["data"]["accessToken"]

    def call(method, path, status, body=None, key=None, error="SLEEP_OVERLAP"):
        headers = {"Idempotency-Key": "test_" + key} if key else None
        result = tools.expect(base, method, path, status, body, token, headers)
        if status == 409:
            assert result["error"]["code"] == error, result["error"]["code"]
            return
        return result["data"]

    family, = call("GET", "/api/v1/families", 200)
    assert family["name"].startswith("test_")

    def baby(label):
        data = call("POST", "/api/v1/families/" + family["id"] + "/babies", 201,
                    {"name": "test_baby_" + label, "birthDate": "2026-01-01", "gender": "girl"})
        return "/api/v1/babies/" + data["id"]

    bp = baby("one")
    path = bp + "/records/sleep"

    def window(start, end, kind="nap"):
        return {"sleepType": kind, "startedAt": "2026-05-02T" + start + ":00Z",
                "endedAt": "2026-05-02T" + end + ":00Z"}

    nap = window("02:00", "03:00")
    first = call("POST", path, 201, nap, "first")
    assert call("POST", path, 201, nap, "first")["id"] == first["id"]
    call("POST", baby("two") + "/records/sleep", 201, nap, "other_baby")
    for i, body in enumerate([nap, window("01:30", "02:15"), window("02:30", "03:30", "night"),
                              window("02:20", "02:40"), window("01:00", "04:00")]):
        call("POST", path, 409, body, "overlap_" + str(i))
    call("POST", path, 201, window("01:00", "02:00"), "before")
    call("POST", path, 201, window("03:00", "04:00"), "after")
    target = path + "/" + first["id"]
    call("PATCH", target, 409, {"baseVersion": "1", "endedAt": "2026-05-02T03:01:00Z"}, "bad_edit")
    call("PATCH", target, 200, {"baseVersion": "1", "startedAt": "2026-05-02T02:10:00Z"}, "edit")
    print("PASS duplicate, partial, containment, cross-type, adjacency, edit, replay and baby isolation")
    snapshots = bp + "/record-snapshots/"
    deleted = call("DELETE", snapshots + "sleep/" + first["id"], 200, {}, "remove")
    replacement = call("POST", path, 201, nap, "replacement")
    restore = snapshots + deleted["snapshotId"] + "/restore"
    call("POST", restore, 409, {}, "blocked_restore")
    call("DELETE", snapshots + "sleep/" + replacement["id"], 200, {}, "free")
    assert call("POST", restore, 200, {}, "restore")["restoredId"] == first["id"]
    print("PASS deleted windows release time and restore cannot overlap")
    night = {"sleepType": "night", "startedAt": "2026-05-02T13:00:00Z", "endedAt": "2026-05-02T23:00:00Z"}
    call("POST", path, 201, night, "night")
    call("POST", path, 409, window("22:30", "23:30"), "morning")
    active = {"sleepType": "nap", "startedAt": "2026-05-02T23:00:00Z"}
    call("POST", path, 201, active, "active")
    call("POST", path, 409, active, "active2", "ACTIVE_SLEEP_EXISTS")
    call("POST", path, 409, window("23:10", "23:20"), "inside_active")
    print("PASS overnight and open-ended intervals")

    def submit(i):
        return tools.http(base, "POST", path, window("06:00", "06:45"), token,
                          {"Idempotency-Key": "test_race_" + str(i)})

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(submit, range(4)))
    assert sorted(status for status, _ in results) == [201, 409, 409, 409]
    assert all(data["error"]["code"] == "SLEEP_OVERLAP" for status, data in results if status == 409)
    print("PASS four concurrent writes produced one record and three conflicts")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    binary = parser.parse_args().binary.resolve(strict=True)
    owned = fixture["FamilyEnvironment"]()
    try:
        owned.start()
        exercise(owned.serve(binary))
    finally:
        owned.close()
        assert not owned.run(["docker", "ps", "-aq", "--filter", "label=growdesk.test.owner=" + owned.owner])
