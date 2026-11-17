#!/usr/bin/env python3
"""Recovery tests for the fixed Passport API installer using only /run files.

Run as root so ownership and private-state checks are real. All paths are
redirected to a disposable /run directory; systemd and the readiness endpoint
are replaced with local test callbacks, so no production service is touched.
"""

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import pwd
import stat
import tempfile
from threading import Thread
import unittest

REPO = Path(__file__).resolve().parents[1]


class ApiHotfixTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(os.geteuid(), 0, "root required for real ownership checks")
        self.temp = tempfile.TemporaryDirectory(prefix="test_growdesk_passport_api_", dir="/run")
        self.root = Path(self.temp.name)
        spec = importlib.util.spec_from_file_location("test_passport_api_installer", REPO / "deploy/passport-api-hotfix.py")
        self.installer = m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)

        m.API = self.root / "growdesk-api"
        m.STATE_PARENT = self.root / "state-parent"
        m.STATE_PARENT.mkdir(mode=0o700)
        m.STATE = m.STATE_PARENT / "release"
        m.LOCK = m.STATE_PARENT / "install.lock"
        self.old_api = b"test_approved_old_api_binary_20261023\n"
        self.new_api = b"test_reviewed_candidate_api_binary_20261023\n"
        m.API.write_bytes(self.old_api)
        ubuntu = pwd.getpwnam("ubuntu")
        os.chown(m.API, ubuntu.pw_uid, ubuntu.pw_gid)
        os.chmod(m.API, 0o755)
        m.OLD_API_SHA = hashlib.sha256(self.old_api).hexdigest()

        m.ARTIFACT = self.root / "fixed-candidate"
        m.ARTIFACT.write_bytes(self.new_api)
        m.NEW_API_SHA = hashlib.sha256(self.new_api).hexdigest()
        m.SOURCE_GATE_RECEIPT = self.root / "source-gate.md"
        m.SOURCE_GATE_RECEIPT.write_bytes(
            b"200 source inputs passed; 12 hash-checked overlay files; 207 unique files.\n")
        m.SOURCE_GATE_SHA256 = self._sha(m.SOURCE_GATE_RECEIPT)
        m.SOURCE_BASELINE_RECEIPT = self.root / "source-baseline.json"
        m.SOURCE_BASELINE_RECEIPT.write_text(json.dumps({
            "baselineInputs": {f"source_{i:03d}.go": f"{i:064x}" for i in range(200)},
        }))
        m.SOURCE_BASELINE_SHA256 = self._sha(m.SOURCE_BASELINE_RECEIPT)
        m.OWNED_PG_RECEIPT = self.root / "owned-pg.json"
        m.OWNED_PG_RECEIPT.write_text(json.dumps({
            "status": "PASS", "top_level_pass": 4, "fail_events": 0, "skip_events": 0,
            "external_provider_calls": False,
            "database_guard": {"host": "127.0.0.1", "database_and_role_exact_match": True},
        }))
        m.OWNED_PG_SHA256 = self._sha(m.OWNED_PG_RECEIPT)
        m.BUILD_RECEIPT = self.root / "build.json"
        m.BUILD_RECEIPT.write_text(json.dumps({
            "source_status": "IMPLEMENTED_NOT_REVIEWED", "deployment_status": "NOT_DEPLOYED",
            "source_gate": {
                "status": "PASS",
                "positive_gate_receipt": {"sha256": m.SOURCE_GATE_SHA256},
                "source_baseline_receipt": {"sha256": m.SOURCE_BASELINE_SHA256},
                "candidate_tree_audit": {
                    "baseline_inputs": 200, "hash_checked_overlays": 12, "expected_union_files": 207,
                    "actual_files": 207, "exact_union": True, "extra_paths": 0,
                    "symlinks": 0, "hash_mismatches": 0,
                },
            },
            "build": {
                "status": "PASS", "binary": str(m.ARTIFACT), "binary_sha256": m.NEW_API_SHA,
                "deployed": False, "target": "linux/arm64",
            },
            "validation": {
                "full_go_test_all": {"status": "PASS_WITH_RECORDED_SKIPS", "pass_events": 444,
                                      "skip_events": 17, "fail_events": 0},
                "connection_request_id_and_stream_race": {"status": "PASS", "pass_events": 28,
                                                           "skip_events": 0, "fail_events": 0},
                "owned_passport_postgres_integration": {
                    "status": "PASS", "top_level_suites": 4, "subtests": 25,
                    "pass_events": 29, "skip_events": 0, "fail_events": 0,
                    "external_provider_calls": False, "receipt_sha256": m.OWNED_PG_SHA256,
                },
            },
            "independent_review": {
                "status": "PASS", "p1_findings": 0, "p2_findings": 0,
                "receipt_path": "review.md",
            },
            "safety_boundary": {
                "production_database_or_api_used": False,
                "production_secrets_or_environment_read": False,
                "external_paid_provider_called": False,
                "main_api_replaced_or_restarted": False,
                "go_candidate_installed": False,
            },
        }))
        m.BUILD_RECEIPT_SHA256 = self._sha(m.BUILD_RECEIPT)
        m.REVIEW_RECEIPT = self.root / "review.md"
        m.REVIEW_RECEIPT.write_text(
            f"Binary SHA-256: {m.NEW_API_SHA}\nReview result: PASS; 0 P1 findings, 0 P2 findings.\n")
        m.REVIEW_RECEIPT_SHA256 = self._sha(m.REVIEW_RECEIPT)
        build = json.loads(m.BUILD_RECEIPT.read_text())
        build["independent_review"]["receipt_sha256"] = m.REVIEW_RECEIPT_SHA256
        m.BUILD_RECEIPT.write_text(json.dumps(build))
        m.BUILD_RECEIPT_SHA256 = self._sha(m.BUILD_RECEIPT)

        self.restart_count = 0
        self.ready_count = 0
        m.validate_unit = lambda: {"FragmentPath": m.UNIT_FRAGMENT}

        def restart():
            self.restart_count += 1

        def ready():
            self.ready_count += 1

        m.restart_service = restart
        m.ready_check = ready

    @staticmethod
    def _sha(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def tearDown(self):
        self.temp.cleanup()

    def test_apply_and_rollback_touch_only_private_test_files(self):
        m = self.installer
        change = m.plan()
        with m.deployment_lock():
            result = m.apply(change)
        self.assertTrue(result["applied"])
        self.assertEqual(m.current_api_sha(), m.NEW_API_SHA)
        self.assertEqual(json.loads((m.STATE / "receipt.json").read_text())["status"], "applied")
        with m.deployment_lock():
            result = m.rollback()
        self.assertTrue(result["rolledBack"])
        self.assertEqual(m.current_api_sha(), m.OLD_API_SHA)
        mode = stat.S_IMODE(m.API.stat().st_mode)
        self.assertEqual(mode, 0o755)
        self.assertEqual(m.API.stat().st_uid, pwd.getpwnam("ubuntu").pw_uid)
        self.assertEqual(self.restart_count, 2)
        self.assertEqual(self.ready_count, 2)

    def test_hard_interruption_after_replace_recovers_from_prepared_receipt(self):
        m = self.installer
        child = os.fork()
        if child == 0:
            replace = m.atomic_api_write

            def interrupt_after_replace(data, metadata, expected_sha):
                replace(data, metadata, expected_sha)
                os._exit(77)

            m.atomic_api_write = interrupt_after_replace
            with m.deployment_lock():
                m.apply(m.plan())
            os._exit(78)
        _, status = os.waitpid(child, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 77)
        receipt = json.loads((m.STATE / "receipt.json").read_text())
        self.assertEqual(receipt["status"], "prepared")
        self.assertEqual(m.current_api_sha(), m.NEW_API_SHA)
        with m.deployment_lock():
            m.rollback()
        self.assertEqual(m.current_api_sha(), m.OLD_API_SHA)
        self.assertEqual(self.restart_count, 1)
        self.assertEqual(self.ready_count, 1)

    def test_rollback_refuses_unknown_concurrent_binary_change(self):
        m = self.installer
        with m.deployment_lock():
            m.apply(m.plan())
        external = b"test_concurrent_operator_binary_change\n"
        m.API.write_bytes(external)
        with m.deployment_lock(), self.assertRaisesRegex(RuntimeError, "post-install API change"):
            m.rollback()
        self.assertEqual(m.API.read_bytes(), external)

    def test_missing_or_tampered_release_pin_fails_before_state_creation(self):
        m = self.installer
        m.BUILD_RECEIPT_SHA256 = "0" * 64
        with self.assertRaisesRegex(RuntimeError, "build receipt changed"):
            m.plan()
        self.assertFalse(m.STATE.exists())
        self.assertEqual(self.restart_count, 0)

    def test_production_gate_is_incomplete_until_fixed_build_and_review_pins_arrive(self):
        spec = importlib.util.spec_from_file_location("pending_passport_api_installer", REPO / "deploy/passport-api-hotfix.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        m.BUILD_RECEIPT_SHA256 = None
        m.target_file = lambda *args, **kwargs: self.fail("pending pin gate reached an API target")
        m.unit_properties = lambda: self.fail("pending pin gate reached systemd metadata")
        with self.assertRaisesRegex(RuntimeError, "release pins incomplete"):
            m.plan()

    def test_unit_validator_rejects_service_coupling_or_launcher_change(self):
        m = self.installer
        expected = {
            "FragmentPath": m.UNIT_FRAGMENT,
            "ExecStart": f"{{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 {m.UNIT_LAUNCHER} {m.API} ; ignore_errors=no ; }}",
            "User": "ubuntu", "WorkingDirectory": m.UNIT_WORKDIR,
            "Type": "simple", "DropInPaths": m.EXPECTED_DROPINS,
            "FailureAction": "none", "SuccessAction": "none", "StartLimitAction": "none",
            "Requires": "system.slice -.mount sysinit.target",
            "Wants": "network-online.target docker.service",
            **{name: "" for name in m.PROPAGATING_PROPERTIES},
            **{name: "" for name in m.RESTART_HOOK_PROPERTIES},
        }
        # Exercise the real validator in a fresh module so unit metadata is
        # fully synthetic and no systemctl call can occur.
        spec = importlib.util.spec_from_file_location("unit_validator", REPO / "deploy/passport-api-hotfix.py")
        validator_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(validator_module)
        validator_module.API = m.API
        validator_module.unit_properties = lambda: expected.copy()
        validator_module.validate_unit()
        expected["PartOf"] = "some-other.service"
        with self.assertRaisesRegex(RuntimeError, "linked-unit relationship"):
            validator_module.validate_unit()
        expected["PartOf"] = ""
        for hook in m.RESTART_HOOK_PROPERTIES:
            expected[hook] = "test_unexpected_hook"
            with self.assertRaisesRegex(RuntimeError, "restart hook"):
                validator_module.validate_unit()
            expected[hook] = ""
        expected["ExecStart"] = "{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 unexpected-launcher ; }"
        with self.assertRaisesRegex(RuntimeError, "environment launcher"):
            validator_module.validate_unit()
        expected["ExecStart"] = f"{{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 {m.UNIT_LAUNCHER} {m.API} unexpected-argument ; }}"
        with self.assertRaisesRegex(RuntimeError, "environment launcher"):
            validator_module.validate_unit()

    def test_readiness_rejects_redirects_and_requires_direct_200(self):
        spec = importlib.util.spec_from_file_location("ready_validator", REPO / "deploy/passport-api-hotfix.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        visits = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                visits.append(self.path)
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/ready")
                elif self.path == "/empty":
                    self.send_response(204)
                else:
                    self.send_response(200)
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            module.READY_URL = base + "/redirect"
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                module.ready_check(timeout_seconds=0.05)
            self.assertEqual(visits, ["/redirect"], "a health redirect must never be followed")
            module.READY_URL = base + "/empty"
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                module.ready_check(timeout_seconds=0.05)
            module.READY_URL = base + "/ready"
            module.ready_check(timeout_seconds=0.5)
            self.assertEqual(visits[-1], "/ready")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
