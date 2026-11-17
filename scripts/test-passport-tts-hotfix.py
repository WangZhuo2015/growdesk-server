#!/usr/bin/env python3
"""Real-file and real-nginx recovery checks, confined to a private /run tree.

Run as root so path ownership checks are exercised rather than mocked. No
production listener, secrets, configuration, database, or service is changed.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]


class HotfixRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(os.geteuid(), 0, "root required for real ownership checks")
        self.temp = tempfile.TemporaryDirectory(prefix="test_growdesk_passport_", dir="/run")
        self.root = Path(self.temp.name)
        spec = importlib.util.spec_from_file_location("test_passport_installer", REPO / "deploy/passport-tts-hotfix.py")
        self.installer = m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        m.STATE_PARENT = self.root / "state"
        m.STATE = m.STATE_PARENT / "release"
        m.RENDERER = self.root / "tts/synthesize.py"
        m.NGINX = self.root / "nginx.d/growdesk.conf"
        m.FORMAT = self.root / "nginx.d/00-growdesk-passport-log.conf"
        m.ROTATE = self.root / "logrotate/growdesk-passport"
        m.LOGDIR = self.root / "logs/passport"
        m.API = self.root / "test_api_binary"
        for path in (m.RENDERER.parent, m.NGINX.parent, m.ROTATE.parent, m.LOGDIR.parent):
            path.mkdir(parents=True)
        old_renderer = Path("/home/ubuntu/growdesk/releases/passport-voice-20261003.53x7uqn0/synthesize.py.final").read_bytes()
        self.assertEqual(hashlib.sha256(old_renderer).hexdigest(), m.OLD_RENDERER)
        m.RENDERER.write_bytes(old_renderer)
        m.API.write_bytes(b"test_api_binary_never_executed")
        m.API_SHA = m.sha(m.API.read_bytes())
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        m.NGINX.write_text(f"server {{\n listen 127.0.0.1:{self.port};\n    location = /api/v1/passport/ws {{\n return 204;\n }}\n}}\n")
        m.OLD_NGINX = m.sha(m.NGINX.read_bytes())
        conf = self.root / "nginx.conf"
        conf.write_text(f"daemon off;\npid {self.root}/nginx.pid;\nerror_log {self.root}/error.log;\nevents {{ worker_connections 16; }}\nhttp {{ access_log off; include {m.NGINX.parent}/*.conf; }}\n")
        environment = {"PATH": "/usr/bin:/bin", "HOME": str(self.root), "TMPDIR": str(self.root)}
        self.nginx = subprocess.Popen(["/usr/sbin/nginx", "-c", str(conf)], env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=.1):
                    break
            except OSError:
                time.sleep(.02)
        else:
            raise RuntimeError("owned test nginx failed to bind")
        # The controlled nginx is real; only its discovery/config path differ.
        m.master_pid = lambda: self.nginx.pid
        m.nginx_test = lambda: subprocess.run(["/usr/sbin/nginx", "-t", "-c", str(conf)], env=environment, check=True, capture_output=True)

    def tearDown(self):
        self.nginx.terminate()
        try:
            self.nginx.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.nginx.kill()
            self.nginx.wait()
        self.temp.cleanup()

    def test_apply_and_rollback_preserve_api(self):
        m = self.installer
        with m.deployment_lock():
            m.apply(m.plan())
        self.assertEqual(m.sha(m.RENDERER.read_bytes()), m.NEW_RENDERER)
        self.assertEqual(json.loads((m.STATE / "receipt.json").read_text())["state"], "applied")
        self.assertEqual(m.sha(m.API.read_bytes()), m.API_SHA)
        with m.deployment_lock():
            m.rollback()
        self.assertEqual(m.sha(m.RENDERER.read_bytes()), m.OLD_RENDERER)
        self.assertEqual(m.sha(m.NGINX.read_bytes()), m.OLD_NGINX)
        self.assertFalse(m.FORMAT.exists())
        self.assertFalse(m.ROTATE.exists())

    def test_hard_interruption_recovers_prepared_journal(self):
        m = self.installer
        child = os.fork()
        if child == 0:
            write = m.atomic_write
            def interrupt(path, data, mode=0o644):
                write(path, data, mode)
                if path == m.RENDERER:
                    os._exit(77)
            m.atomic_write = interrupt
            with m.deployment_lock():
                m.apply(m.plan())
            os._exit(78)
        _, status = os.waitpid(child, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 77)
        self.assertEqual(json.loads((m.STATE / "receipt.json").read_text())["state"], "prepared")
        self.assertEqual(m.sha(m.RENDERER.read_bytes()), m.NEW_RENDERER)
        with m.deployment_lock():
            m.rollback()
        self.assertEqual(m.sha(m.RENDERER.read_bytes()), m.OLD_RENDERER)
        self.assertEqual(m.sha(m.NGINX.read_bytes()), m.OLD_NGINX)

    def test_rollback_refuses_unknown_concurrent_edit(self):
        m = self.installer
        with m.deployment_lock():
            m.apply(m.plan())
        external_edit = m.NGINX.read_bytes() + b"# test_concurrent_operator_edit\n"
        m.NGINX.write_bytes(external_edit)
        with m.deployment_lock(), self.assertRaisesRegex(RuntimeError, "post-install change"):
            m.rollback()
        self.assertEqual(m.NGINX.read_bytes(), external_edit)
        self.assertEqual(m.sha(m.RENDERER.read_bytes()), m.NEW_RENDERER)

    def test_unreviewed_format_fails_before_install(self):
        m = self.installer
        unsafe = self.root / "test_unreviewed_format.conf"
        unsafe.write_text("log_format unexpected '$request';\n")
        m.FORMAT_SOURCE = unsafe
        with self.assertRaises(RuntimeError):
            m.plan()
        self.assertFalse(m.STATE.exists())
        self.assertEqual(m.sha(m.RENDERER.read_bytes()), m.OLD_RENDERER)

    def test_symlink_state_parent_is_rejected(self):
        m = self.installer
        other = self.root / "test_other_directory"
        other.mkdir()
        m.STATE_PARENT.symlink_to(other, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "unprotected install directory"):
            with m.deployment_lock():
                self.fail("symlink state parent accepted")
        self.assertEqual(list(other.iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
