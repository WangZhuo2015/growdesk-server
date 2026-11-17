#!/usr/bin/env python3
"""Isolated recovery tests for the fixed Web publisher.

Requires root for real owner/mode checks. Every writable path is redirected
to a disposable /run directory; systemd is a fixed local test boundary and
readiness uses an owned loopback HTTP server. No real unit, database, or Web
service is contacted.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
from threading import Thread
import unittest

REPO = Path(__file__).resolve().parents[1]


class GptFeaturesWebTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(os.geteuid(), 0, "run with sudo -n: root ownership checks are part of this test")
        self.temp = tempfile.TemporaryDirectory(prefix="test_unified_settings_web_", dir="/run")
        self.root = Path(self.temp.name)
        spec = importlib.util.spec_from_file_location("unified_settings_web_test", REPO / "deploy/gpt-features-web.py")
        self.tool = m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        m._HELPER = None
        m.READY_TIMEOUT_SECONDS = 1

        self.pkg = self.root / "candidate"
        self.pkg.mkdir()
        (self.pkg / "node_modules").mkdir()
        (self.pkg / ".next").mkdir()
        (self.pkg / "server.js").write_text("test server entry\n")
        (self.pkg / "node_modules/shared.js").write_text("test shared module\n")
        os.symlink("../node_modules/shared.js", self.pkg / ".next/shared.js")

        donor_bytes = {
            name: f"test donor {index}\n".encode()
            for index, name in enumerate(('components/ui/ChatGPTPlanControls.tsx', 'components/ui/LlmFeaturePreferences.tsx', 'lib/llm-preference-client-cache.ts', 'lib/llm-preferences.ts', 'lib/llm-context.ts', 'lib/llm-provenance.ts', 'lib/chatgpt-plan/task-adapter.ts', 'lib/chatgpt-plan/core.d.mts', 'lib/ai-daily-summary.ts', 'lib/ai-tips.ts', 'app/api/ai/parse-record/route.ts', 'app/api/ai/parse-nutrition/route.ts', 'app/api/growth/ocr/route.ts', 'app/api/medical/ocr/route.ts', 'app/api/agent/voice/route.ts', 'tests/unit/llm-preferences-ui.test.mjs', 'tests/unit/chatgpt-plan-task-adapter.test.ts', 'tests/unit/llm-preferences.test.ts', 'tests/unit/llm-provenance.test.ts'))
        }
        for name, data in donor_bytes.items():
            path = self.pkg / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        m.FEATURE_DONORS = {name: hashlib.sha256(data).hexdigest() for name, data in donor_bytes.items()}
        files = {}
        for path in self.pkg.rglob("*"):
            if path.is_file() and not path.is_symlink():
                files[path.relative_to(self.pkg).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        links = {".next/shared.js": "../node_modules/shared.js"}

        m.SOURCE_WEB_PACKAGE = self.pkg
        m.SOURCE_MANIFEST = self.root / "source-manifest.json"
        source = {"status": "IMPLEMENTED_NOT_REVIEWED", "featureDonors": m.FEATURE_DONORS}
        source_bytes = json.dumps(source, sort_keys=True).encode() + b"\n"
        m.SOURCE_MANIFEST.write_bytes(source_bytes)
        m.SOURCE_MANIFEST_SHA256 = hashlib.sha256(source_bytes).hexdigest()
        m.ARTIFACT_MANIFEST = self.root / "artifact-manifest.json"
        manifest = {
            "candidate": str(self.pkg), "files": files, "links": links,
            "metadataAudit": "PASS", "sourceManifestSha256": m.SOURCE_MANIFEST_SHA256,
        }
        artifact_bytes = json.dumps(manifest, sort_keys=True).encode() + b"\n"
        m.ARTIFACT_MANIFEST.write_bytes(artifact_bytes)
        m.ARTIFACT_MANIFEST_SHA256 = hashlib.sha256(artifact_bytes).hexdigest()

        m.LAUNCHER_SOURCE = self.root / "launch-web.py"
        m.LAUNCHER_SOURCE.write_text("test web launcher\n")
        m.LAUNCHER_SHA256 = self._sha(m.LAUNCHER_SOURCE)
        m.OVERRIDE_SOURCE = self.root / "override.conf"
        m.OVERRIDE_SOURCE.write_text("[Service]\nExecStartPre=\nExecStart=\nExecStart=/usr/bin/python3 /test/launcher\n")
        m.OVERRIDE_SHA256 = self._sha(m.OVERRIDE_SOURCE)
        m.OLD_DROPIN_SHA256 = ""

        m.RELEASE_ROOT = self.root / "release/20261023"
        m.RELEASE_ROOT.parent.mkdir()
        m.RELEASE_WEB = m.RELEASE_ROOT / "web"
        m.RELEASE_LAUNCHER = m.RELEASE_ROOT / "launchers/launch-web.py"
        m.RELEASE_OVERRIDE = m.RELEASE_ROOT / "launchers/override.conf"
        m.RELEASE_ARTIFACT_MANIFEST = m.RELEASE_ROOT / "artifact-manifest.json"
        m.RELEASE_SOURCE_MANIFEST = m.RELEASE_ROOT / "source-manifest.json"
        m.RELEASE_METADATA = None

        m.STATE_PARENT = self.root / "var/lib/growdesk-unified-settings"
        m.STATE_PARENT.parent.mkdir(parents=True)
        m.STATE = m.STATE_PARENT / "20261023"
        m.LOCK = m.STATE_PARENT / "install.lock"
        m.RECEIPT = m.STATE / "receipt.json"

        m.UNIT_DIR = self.root / "etc/systemd/system/baby-panel.service.d"
        m.UNIT_DIR.mkdir(parents=True)
        m.OLD_DROPIN = m.UNIT_DIR / "90-llm-settings-20261023.conf"
        m.OLD_DROPIN.write_text("[Service]\nExecStart=old\n")
        m.OLD_DROPIN_SHA256 = self._sha(m.OLD_DROPIN)
        m.PREVIOUS_SETTINGS_DROPIN = m.UNIT_DIR / "91-unified-settings-20261023.conf"
        m.PREVIOUS_SETTINGS_DROPIN.write_text("[Service]\nExecStart=previous-settings\n")
        m.PREVIOUS_SETTINGS_DROPIN_SHA256 = self._sha(m.PREVIOUS_SETTINGS_DROPIN)
        m.NEW_DROPIN = m.UNIT_DIR / "92-gpt-features-20261023.conf"
        m.UNIT_FRAGMENT = str(self.root / "etc/systemd/system/baby-panel.service")
        m.OLD_LAUNCHER = "/test/old-launch-web.py"
        m.NEW_LAUNCHER = str(m.RELEASE_LAUNCHER)
        m.UNIT_WORKDIR = "/test/old-web-root"
        m.PRESERVED_UNITS = ("growdesk-api.service", "growdesk-mcp-api.service", "growdesk-mcp-web.service")

        self.force_settings_failure = False
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/settings" and self.server.owner.force_settings_failure:
                    code = 500
                else:
                    code = 200 if self.path in {"/", "/settings"} else 401 if self.path == "/api/ai/preferences" else 404
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.owner = self
        self.http_thread = Thread(target=self.http.serve_forever, daemon=True)
        self.http_thread.start()
        m.WEB_PORT = self.http.server_port

        self.systemctl_calls = []
        self.fail_restart_once = False
        self.fail_reload_once = False
        self.manager_has_92 = False
        self.preserved_pids = {unit: 41001 for unit in m.PRESERVED_UNITS}

        def fake_systemctl(args):
            self.systemctl_calls.append(tuple(args))
            if args[0] == "show" and args[1] == m.SERVICE:
                launcher = m.NEW_LAUNCHER if self.manager_has_92 else m.OLD_LAUNCHER
                dropins = [str(m.OLD_DROPIN), str(m.PREVIOUS_SETTINGS_DROPIN)] + ([str(m.NEW_DROPIN)] if self.manager_has_92 else [])
                pre_hook = ""
                values = {
                    "FragmentPath": m.UNIT_FRAGMENT,
                    "ExecStart": f"{{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 {launcher} ; ignore_errors=no ; }}",
                    "ExecStartPre": pre_hook,
                    "User": "ubuntu", "Group": "", "WorkingDirectory": m.UNIT_WORKDIR,
                    "Requires": "system.slice -.mount sysinit.target", "Wants": "network-online.target",
                    "Conflicts": "shutdown.target",
                    "Type": "simple", "DropInPaths": " ".join(dropins),
                    "FailureAction": "none", "SuccessAction": "none", "StartLimitAction": "none",
                    **{name: "" for name in (*m.RELATION_PROPERTIES, *m.HOOK_PROPERTIES)},
                }
                return "".join(f"{key}={value}\n" for key, value in values.items())
            if args[0] == "show" and args[1] in m.PRESERVED_UNITS:
                return f"MainPID={self.preserved_pids[args[1]]}\nActiveState=active\n"
            if args == ["daemon-reload"]:
                if self.fail_reload_once:
                    self.fail_reload_once = False
                    raise subprocess.CalledProcessError(1, args)
                self.manager_has_92 = m.NEW_DROPIN.exists()
                return ""
            if args == ["restart", m.SERVICE]:
                if self.fail_restart_once:
                    self.fail_restart_once = False
                    raise subprocess.CalledProcessError(1, args)
                return ""
            raise AssertionError(f"unexpected systemctl command in isolated test: {args}")

        m._SYSTEMCTL = fake_systemctl

    @staticmethod
    def _sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        self.http_thread.join(timeout=2)
        self.temp.cleanup()

    def test_prepare_verifies_exact_layout_and_does_not_overwrite(self):
        m = self.tool
        first = m.prepare()
        self.assertEqual(first["status"], "prepared")
        self.assertEqual(m._verify_release_at(m.RELEASE_ROOT)["symlinkCount"], 1)
        pinned = (m.RELEASE_WEB / "server.js").read_bytes()
        second = m.prepare()
        self.assertEqual(second["status"], "already-prepared")
        self.assertEqual((m.RELEASE_WEB / "server.js").read_bytes(), pinned)
        self.assertEqual({p.name for p in m.RELEASE_ROOT.iterdir()}, {
            "web", "launchers", "artifact-manifest.json", "source-manifest.json",
        })
        self.assertTrue((m.RELEASE_OVERRIDE).read_text().startswith("[Service]\nExecStartPre=\n"))

    def test_apply_and_rollback_use_real_no_replace_dropin_and_keep_other_pids(self):
        m = self.tool
        m.prepare()
        result = m.apply()
        self.assertEqual(result["readiness"], {"/settings": 200, "/api/ai/preferences": 401})
        self.assertEqual(m.NEW_DROPIN.read_bytes(), m.OVERRIDE_SOURCE.read_bytes())
        self.assertEqual(m.NEW_DROPIN.stat().st_nlink, 1)
        receipt = json.loads(m.RECEIPT.read_text())
        self.assertEqual(receipt["status"], "applied")
        restarts = [call for call in self.systemctl_calls if call[:2] == ("restart", m.SERVICE)]
        self.assertEqual(len(restarts), 1)
        self.assertFalse(any(call[:1] == ("restart",) and call[1] != m.SERVICE for call in self.systemctl_calls))
        rolled = m.rollback()
        self.assertEqual(rolled["status"], "rolled-back")
        self.assertEqual(rolled["readiness"], {"/": 200, "/api/ai/preferences": 401})
        self.assertTrue(rolled["preservedServicesUnchanged"])
        self.assertFalse(m.NEW_DROPIN.exists())
        self.assertEqual(m.OLD_DROPIN.read_text(), "[Service]\nExecStart=old\n")
        self.assertEqual(json.loads(m.RECEIPT.read_text())["status"], "rolled-back")

    def test_crash_after_daemon_reload_is_recovered_by_rollback(self):
        m = self.tool
        m.prepare()
        self.fail_restart_once = True
        with self.assertRaises(subprocess.CalledProcessError):
            m._apply_transaction()  # Simulate interruption before public recovery runs.
        self.assertTrue(m.NEW_DROPIN.exists())
        receipt = json.loads(m.RECEIPT.read_text())
        self.assertEqual(receipt["status"], "prepared")
        self.assertEqual(receipt["phase"], "restart-requested")
        result = m.rollback()
        self.assertEqual(result["status"], "rolled-back")
        self.assertTrue(result["babyPanelRestarted"])
        self.assertFalse(m.NEW_DROPIN.exists())
        self.assertFalse(self.manager_has_92)
        self.assertEqual(json.loads(m.RECEIPT.read_text())["status"], "rolled-back")

    def test_prepared_receipt_resume_finishes_without_release_report_local(self):
        m = self.tool
        m.prepare()
        self.fail_restart_once = True
        with self.assertRaises(subprocess.CalledProcessError):
            m._apply_transaction()
        result = m.apply()
        self.assertEqual(result["status"], "applied")
        self.assertEqual(json.loads(m.RECEIPT.read_text())["status"], "applied")

    def test_readiness_failure_auto_restores_old_web(self):
        m = self.tool
        m.prepare()
        self.force_settings_failure = True
        with self.assertRaisesRegex(RuntimeError, "automatic rollback completed"):
            m.apply()
        self.assertFalse(m.NEW_DROPIN.exists())
        self.assertFalse(self.manager_has_92)
        receipt = json.loads(m.RECEIPT.read_text())
        self.assertEqual(receipt["status"], "rolled-back")
        self.assertEqual(receipt["rollbackReadiness"], {"/": 200, "/api/ai/preferences": 401})

    def test_prepared_resume_rejects_changed_fixed_payload_and_auto_restores(self):
        m = self.tool
        m.prepare()
        self.fail_restart_once = True
        with self.assertRaises(subprocess.CalledProcessError):
            m._apply_transaction()
        pinned_file = m.RELEASE_WEB / "server.js"
        pinned_file.write_text("tampered payload\n")
        with self.assertRaisesRegex(RuntimeError, "automatic rollback completed"):
            m.apply()
        self.assertEqual(pinned_file.read_text(), "tampered payload\n")
        self.assertFalse(m.NEW_DROPIN.exists())
        self.assertFalse(self.manager_has_92)

    def test_prestart_recovery_rejects_new_payload_outside_exact_manifest(self):
        m = self.tool
        m.prepare()
        self.fail_reload_once = True
        with self.assertRaises(subprocess.CalledProcessError):
            m._apply_transaction()
        self.assertEqual(json.loads(m.RECEIPT.read_text())["phase"], "dropin-installed")
        cache = m.RELEASE_WEB / ".next/cache"
        cache.mkdir(parents=True)
        (cache / "unexpected.bin").write_bytes(b"new unmanifested payload")
        with self.assertRaisesRegex(RuntimeError, "automatic rollback completed"):
            m.apply()
        self.assertTrue((cache / "unexpected.bin").exists())
        self.assertFalse(m.NEW_DROPIN.exists())
        self.assertFalse(self.manager_has_92)

    def test_runtime_cache_and_data_are_allowed_but_pinned_code_remains_checked(self):
        m = self.tool
        m.prepare()
        m.apply()
        (m.RELEASE_WEB / ".next/cache").mkdir(parents=True)
        (m.RELEASE_WEB / ".next/cache/runtime.bin").write_bytes(b"cache\n")
        (m.RELEASE_WEB / "data").mkdir()
        (m.RELEASE_WEB / "data/archiveBuffer.bin").write_bytes(b"runtime data\n")
        result = m.apply()
        self.assertEqual(result["status"], "already-applied")
        (m.RELEASE_WEB / "server.js").write_text("modified fixed code\n")
        with self.assertRaisesRegex(RuntimeError, "automatic rollback completed"):
            m.apply()
        self.assertFalse(m.NEW_DROPIN.exists())

    def test_rollback_does_not_block_on_unrelated_pid_drift(self):
        m = self.tool
        m.prepare()
        m.apply()
        self.preserved_pids[m.PRESERVED_UNITS[0]] += 1
        result = m.rollback()
        self.assertEqual(result["status"], "rolled-back")
        self.assertFalse(result["preservedServicesUnchanged"])
        self.assertFalse(m.NEW_DROPIN.exists())

    def test_unknown_dropin_or_tampered_90_is_preserved_and_refused(self):
        m = self.tool
        m.prepare()
        unknown = m.UNIT_DIR / "operator.conf"
        unknown.write_text("preserve this\n")
        with self.assertRaisesRegex(RuntimeError, "unknown or missing baby-panel drop-in"):
            m.apply()
        self.assertEqual(unknown.read_text(), "preserve this\n")
        self.assertFalse(m.NEW_DROPIN.exists())
        unknown.unlink()
        m.OLD_DROPIN.write_text("changed by operator\n")
        with self.assertRaisesRegex(RuntimeError, "90 LLM drop-in changed"):
            m.apply()
        self.assertEqual(m.OLD_DROPIN.read_text(), "changed by operator\n")

    def test_source_inventory_rejects_unmanifested_file_and_symlink_escape(self):
        m = self.tool
        (self.pkg / "extra.txt").write_text("unmanifested\n")
        with self.assertRaisesRegex(RuntimeError, "files or symlinks differ"):
            m.verify_source_package()
        (self.pkg / "extra.txt").unlink()
        (self.pkg / ".next/shared.js").unlink()
        os.symlink("/etc/passwd", self.pkg / ".next/shared.js")
        with self.assertRaisesRegex(RuntimeError, "unsafe symlink target|escapes its root"):
            m.verify_source_package()

    def test_previous_settings_dropin_is_preserved_and_checksum_guarded(self):
        m = self.tool
        m.prepare()
        m.PREVIOUS_SETTINGS_DROPIN.write_text("operator settings change\n")
        with self.assertRaisesRegex(RuntimeError, "91 settings drop-in changed"):
            m.apply()
        self.assertEqual(m.PREVIOUS_SETTINGS_DROPIN.read_text(), "operator settings change\n")
        self.assertFalse(m.NEW_DROPIN.exists())
        self.assertFalse(any(call[0] == "restart" for call in self.systemctl_calls))

    def test_runtime_cannot_add_unmanifested_next_server_code(self):
        m = self.tool
        m.prepare()
        m.apply()
        code = m.RELEASE_WEB / ".next/server/unknown.js"
        code.parent.mkdir(parents=True)
        code.write_text("unknown runtime code\n")
        with self.assertRaisesRegex(RuntimeError, "automatic rollback completed"):
            m.apply()
        self.assertFalse(m.NEW_DROPIN.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
