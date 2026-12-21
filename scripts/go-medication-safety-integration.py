#!/usr/bin/env python3
"""Verify medication confirmation and concurrency against owned PostgreSQL and Redis."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("go_integration", ROOT / "scripts/go-integration.py")
assert SPEC and SPEC.loader
TOOLS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TOOLS)


def check(owned, base):
    access = TOOLS.expect(base, "POST", "/api/v1/auth/register", 201, {
        "username": "test_medication_safety_" + owned.owner,
        "displayName": "test_medication_safety",
        "password": "test_medication_password_12345",
    })["data"]["accessToken"]

    family = TOOLS.expect(base, "POST", "/api/v1/families", 201, {
        "name": "test_family_medication_safety", "timeZone": "Asia/Shanghai",
    }, access)["data"]["id"]
    baby = TOOLS.expect(base, "POST", f"/api/v1/families/{family}/babies", 201, {
        "name": "test_baby_medication_safety", "birthDate": "2025-06-01", "gender": "girl",
    }, access)["data"]["id"]
    path = f"/api/v1/babies/{baby}/medication-records"

    def send(method, url, body=None, key=""):
        return TOOLS.http(base, method, url, body, access, {"Idempotency-Key": key} if key else None)

    def ledger_count(expected):
        assert owned.sql(f"SELECT COUNT(*) FROM medication_records WHERE baby_id='{baby}'") == str(expected)
        assert owned.sql(f"SELECT COUNT(*) FROM timeline_entries WHERE baby_id='{baby}' AND entity_type='medication'") == str(expected)

    dose = {
        "medicineName": "美林 布洛芬混悬液 20 mg/mL",
        "doseAmount": 1, "doseUnit": "mL",
        "administeredAt": "2025-07-16T08:00:00+08:00", "weightKg": 12,
    }
    assert send("POST", path, {**dose, "weightKg": 0})[0] == 400
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(send, "POST", path, dose, f"test_guard_{index}") for index in range(2)]
        results = dict(request.result() for request in requests)
    assert set(results) == {201, 409}, set(results)
    first = results[201]["data"]
    assert results[409]["error"]["code"] == "MEDICATION_SAFETY_CONFIRMATION_REQUIRED"
    assert any("相隔不足" in warning for warning in results[409]["error"]["details"]["warnings"])
    assert first["safety"]["warnings"] == []
    ledger_count(1)

    code, edited = send("PATCH", f"{path}/{first['id']}", {"notes": "test_edited", "baseVersion": first["version"], "weightKg": 12})
    assert code == 200 and edited["data"]["safety"]["warnings"] == [], (code, edited)
    earlier = {**dose, "administeredAt": "2025-07-16T03:00:00+08:00"}
    code, blocked = send("POST", path, earlier, "test_backfill")
    assert code == 409 and any("相隔不足" in warning for warning in blocked["error"]["details"]["warnings"]), (code, blocked)
    ledger_count(1)
    code, confirmed = send("POST", path, {**earlier, "acknowledgeActualAdministration": True}, "test_backfill")
    assert code == 201 and confirmed["data"]["safety"]["warnings"], (code, confirmed)
    del earlier["weightKg"]
    code, replayed = send("POST", path, earlier, "test_backfill")
    assert code == 201 and replayed["data"]["id"] == confirmed["data"]["id"], (code, replayed)
    assert "weightKg" not in replayed["data"] and "acknowledgeActualAdministration" not in replayed["data"]
    ledger_count(2)
    print("PASS native medication safety concurrency, backfill, edit, confirmation and replay")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--postgres-image", default="postgres:18")
    args = parser.parse_args()

    class Environment(TOOLS.OwnedEnvironment):
        def container(self, image, options, command=None):
            return super().container(args.postgres_image if image == "postgres:18" else image, options, command)

    owned = Environment()
    try:
        owned.start()
        check(owned, owned.serve(args.binary))
    finally:
        owned.close()


if __name__ == "__main__":
    main()
