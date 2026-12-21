#!/usr/bin/python3
"""Pure execve-mock checks for launchers; no service or env file is opened."""
import json
import os
from pathlib import Path
import runpy
from unittest import mock

ROOT = Path(__file__).resolve().parent
STRIP_NAMES = Path("/home/ubuntu/growdesk/push-releases/web-push-20261006/environment-strip-names.json")
names = json.loads(STRIP_NAMES.read_text(encoding="utf-8"))
assert isinstance(names, list) and all(isinstance(n, str) for n in names)

class ExecCaptured(Exception):
    pass

def run_launcher(filename, initial_env):
    captured = {}
    def fake_execve(path, argv, env):
        captured.update(path=path, argv=list(argv), env=dict(env))
        raise ExecCaptured
    with mock.patch.dict(os.environ, initial_env, clear=True):
        with mock.patch("os.execve", fake_execve):
            try:
                runpy.run_path(str(ROOT / filename), run_name="__main__")
            except ExecCaptured:
                pass
            else:
                raise AssertionError(f"{filename}: launcher did not exec")
    return captured

synthetic = {name: "synthetic-value" for name in names}
synthetic.update({
    "JWT_SECRET": "synthetic-test-secret",
    "DATABASE_URL": "synthetic-test-db-url",
    "HOST": "0.0.0.0",
    "PORT": "9999",
    "PUBLIC_BASE_URL": "https://old.invalid",
    "GROWDESK_BACKEND": "sqlite",
    "GROWDESK_API_URL": "http://old.invalid",
    "TAVILY_API_KEY": "synthetic-tavily-key",
    "LLM_PROFILE": "synthetic-llm-profile",
})
api = run_launcher("launch-api.py", synthetic)
assert api["path"] == "/home/ubuntu/growdesk/mcp-releases/20261020/api/growdesk-api"
assert api["argv"] == [api["path"]]
assert api["env"]["GROWDESK_ENV"] == "production"
assert api["env"]["HOST"] == "127.0.0.1" and api["env"]["PORT"] == "3092"
assert api["env"]["PUBLIC_BASE_URL"] == "https://baby.zwang.fun"
assert api["env"]["JWT_SECRET"] == "synthetic-test-secret"
assert api["env"]["DATABASE_URL"] == "synthetic-test-db-url"
api_forced = {"GROWDESK_ENV", "HOST", "PORT", "PUBLIC_BASE_URL"}
assert all(name not in api["env"] for name in names if name not in api_forced)

web = run_launcher("launch-web.py", synthetic)
assert web["path"] == "/usr/bin/node"
assert web["argv"] == ["/usr/bin/node", "/home/ubuntu/growdesk/mcp-releases/20261020/web/standalone/server.js"]
we = web["env"]
assert we["NODE_ENV"] == "production" and we["HOSTNAME"] == "127.0.0.1" and we["PORT"] == "3091"
assert we["HOST"] == "127.0.0.1"
assert we["GROWDESK_ENV"] == "production" and we["GROWDESK_ENABLED"] == "true" and we["GROWDESK_BACKEND"] == "go"
assert we["GROWDESK_API_URL"] == "http://127.0.0.1:3092" and we["GROWDESK_GO_API_URL"] == "http://127.0.0.1:3092"
assert all(we[name] == "https://baby.zwang.fun" for name in ("GROWDESK_WEB_ORIGIN", "PUBLIC_BASE_URL", "NEXT_PUBLIC_APP_URL", "APP_URL", "BABY_PANEL_URL"))
assert we["DATABASE_URL"] == "file:/tmp/growdesk-mcp-web-disabled.sqlite"
assert we["JWT_SECRET"] == "synthetic-test-secret"
assert we["TAVILY_API_KEY"] == "synthetic-tavily-key"
assert we["LLM_PROFILE"] == "synthetic-llm-profile"
web_forced = {"NODE_ENV", "HOST", "HOSTNAME", "PORT", "GROWDESK_ENV", "GROWDESK_ENABLED", "GROWDESK_BACKEND", "GROWDESK_API_URL", "GROWDESK_GO_API_URL", "GROWDESK_WEB_ORIGIN", "PUBLIC_BASE_URL", "NEXT_PUBLIC_APP_URL", "APP_URL", "BABY_PANEL_URL", "DATABASE_URL"}
assert all(we[name] == synthetic[name] for name in names if name not in web_forced)
print("launcher exec-mock checks passed; only synthetic environment was used")
