#!/usr/bin/env python3
"""Real Next BFF + owned Go/PG + virtual ChatGPT Responses feature checks.

Run only with env -i and explicit /tmp build candidates. The Node preload sends
the exact ChatGPTPlan models, refresh, and Responses URLs to a loopback provider
and blocks every other non-loopback fetch. No provider credential leaves this
process.
"""
from __future__ import annotations

import argparse
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.2:3089"
ALLOWED_ENV = {
    "PATH", "HOME", "GOCACHE", "GOPATH", "GOMODCACHE", "TMPDIR", "LC_CTYPE",
    "GOPROXY", "GOSUMDB", "GOENV", "GOTOOLCHAIN", "DOCKER_CONFIG",
}


def load_owned_environment():
    spec = importlib.util.spec_from_file_location("growdesk_owned_gpt_web", ROOT / "scripts/go-integration.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load the existing OwnedEnvironment")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.OwnedEnvironment


def require_clean_environment() -> None:
    unexpected = set(os.environ) - ALLOWED_ENV
    if unexpected:
        raise RuntimeError("run with env -i and an explicit build-only allowlist; inherited service configuration is forbidden")
    if not os.environ.get("PATH"):
        raise RuntimeError("PATH is required")


def request(base: str, method: str, path: str, body=None, *, cookie=None, token=None, origin=True):
    headers = {"Accept": "application/json"}
    if origin:
        headers["Origin"] = BASE
    if cookie:
        headers["Cookie"] = cookie
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        response = urllib.request.urlopen(req, timeout=20)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        raw = response.read()
        try:
            value = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            value = {"raw": raw[:1200].decode("utf-8", "replace")}
        return response.status, value, response.headers


def expect(base: str, method: str, path: str, status: int, body=None, **kwargs):
    actual, value, headers = request(base, method, path, body, **kwargs)
    if actual != status:
        error = value.get("error", {}) if isinstance(value, dict) else {}
        code = error.get("code", value.get("code", "unexpected_success")) if isinstance(error, dict) else "unexpected_success"
        raise AssertionError(f"{method} {path}: expected {status}, got {actual} ({code})")
    return value, headers


def api_user(api: str, owner: str, suffix: str):
    username = f"test_gpt_features_{owner}_{suffix}"
    password = "test_password_" + secrets.token_hex(12)
    status, registered, _ = request(api, "POST", "/api/v1/auth/register", {
        "username": username, "password": password,
        "displayName": "test_gpt_features_" + suffix, "deviceLabel": "test_gpt_features",
    })
    # Registration is expected to be 201 and returns the real test principal
    # used by the production auth/session implementation.
    if status != 201 or not isinstance(registered, dict) or not registered.get("data", {}).get("user", {}).get("id"):
        raise AssertionError("owned Go registration did not return a test principal")
    data = registered["data"]
    return {"username": username, "password": password, "id": data["user"]["id"], "api_token": data["accessToken"]}


def bff_cookie(username: str, password: str):
    _, headers = expect(BASE, "POST", "/api/auth/login", 200, {"username": username, "password": password})
    pairs = []
    for value in headers.get_all("Set-Cookie", []):
        pair = value.split(";", 1)[0]
        if "=" in pair and pair.split("=", 1)[1]:
            pairs.append(pair)
    if not pairs:
        raise AssertionError("real Next login did not issue a BFF cookie")
    return "; ".join(pairs)


def standalone_guard(candidate: Path) -> Path:
    if candidate.is_symlink() or not candidate.is_dir():
        raise RuntimeError("--standalone must be an existing, real directory")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(Path("/tmp")):
        raise RuntimeError("--standalone must resolve inside /tmp")
    spec = importlib.util.spec_from_file_location("growdesk_web_candidate_audit", ROOT / "scripts/stage-llm-settings-web.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load the Web candidate filesystem audit")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.audit_candidate_tree(resolved)
    server = resolved / "server.js"
    if not server.is_file() or server.is_symlink():
        raise RuntimeError("--standalone must contain its owned server.js")
    return resolved


def make_preload(path: Path, blocked_log: Path) -> None:
    source = r'''import fs from "node:fs";
import net from "node:net";
const originalFetch = globalThis.fetch.bind(globalThis);
const bridge = new URL(process.env.GROWDESK_TEST_PROVIDER_URL);
const blockedLog = process.env.GROWDESK_TEST_BLOCKED_FETCH_LOG;
function blocked(url, kind) {
  try { fs.appendFileSync(blockedLog, JSON.stringify({ kind, origin: url.origin, path: url.pathname }) + "\n", { mode: 0o600 }); } catch {}
  throw new TypeError("outbound network blocked by owned integration test");
}
function loopback(host) { return host === "127.0.0.1" || host === "127.0.0.2" || host === "localhost" || host === "::1" || host === "[::1]"; }
globalThis.fetch = async (input, init) => {
  const url = new URL(typeof input === "string" || input instanceof URL ? String(input) : input.url);
  let path = null;
  if (url.origin === "https://api.openai.com" && url.pathname === "/v1/models") path = "/openai/v1/models";
  if (url.origin === "https://api.openai.com" && url.pathname === "/v1/responses") path = "/openai/v1/responses";
  if (url.origin === "https://auth.openai.com" && url.pathname === "/api/accounts/oauth/token") path = "/openai/auth/token";
  if (path) {
    const target = new URL(path + url.search, bridge);
    if (input instanceof Request) return originalFetch(new Request(target, input), init);
    return originalFetch(target, init);
  }
  if (!loopback(url.hostname)) return blocked(url, "fetch");
  return originalFetch(input, init);
};
const originalConnect = net.Socket.prototype.connect;
net.Socket.prototype.connect = function (...args) {
  const options = args[0] && typeof args[0] === "object" ? args[0] : { host: typeof args[1] === "string" ? args[1] : "localhost" };
  const host = options.host || options.hostname || "localhost";
  if (!loopback(String(host))) {
    try { fs.appendFileSync(blockedLog, JSON.stringify({ kind: "socket", host: String(host) }) + "\n", { mode: 0o600 }); } catch {}
    throw new Error("outbound socket blocked by owned integration test");
  }
  return originalConnect.apply(this, args);
};
'''
    path.write_text(source, encoding="utf-8")
    path.chmod(0o600)


class VirtualProvider(BaseHTTPRequestHandler):
    records = {"models": [], "refresh": [], "responses": [], "api": [], "unexpected": []}
    lock = threading.Lock()
    allowed_tokens = {}
    api_key = ""
    profile_models = None

    def log_message(self, *_):
        pass

    def body(self):
        return self.rfile.read(int(self.headers.get("Content-Length", "0")))

    def send_json(self, value, status=200):
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/openai/v1/models":
            authorization = self.headers.get("Authorization")
            with self.lock:
                self.records["models"].append({"authorization": authorization})
            if authorization not in self.allowed_tokens.values():
                self.send_json({"error": "synthetic unauthorized"}, 401)
                return
            self.send_json({"models": self.profile_models})
            return
        with self.lock:
            self.records["unexpected"].append({"method": "GET", "path": self.path})
        self.send_json({"error": "unexpected virtual provider request"}, 404)

    def do_POST(self):
        raw = self.body()
        if self.path == "/openai/auth/token":
            form = urllib.parse.parse_qs(raw.decode("utf-8"), strict_parsing=False)
            refresh_token = form.get("refresh_token", [""])[0]
            with self.lock:
                self.records["refresh"].append({"grant_type": form.get("grant_type", [""])[0], "refresh_token": refresh_token})
            if form.get("grant_type", [""])[0] != "refresh_token" or refresh_token not in self.allowed_tokens:
                self.send_json({"error": "invalid_grant"}, 400)
                return
            access = self.allowed_tokens[refresh_token]
            self.send_json({
                "access_token": access.removeprefix("Bearer "),
                "refresh_token": refresh_token + "_rotated",
                "expires_in": 3600,
                "token_type": "Bearer",
                "scope": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
            })
            return
        if self.path == "/openai/v1/responses":
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                self.send_json({"error": "invalid synthetic request"}, 400)
                return
            observed = {
                "model": payload.get("model"),
                "authorization": self.headers.get("Authorization"),
                "input": payload.get("input"),
                "text": json.dumps(payload.get("input", []), ensure_ascii=False),
            }
            with self.lock:
                self.records["responses"].append(observed)
            if observed["authorization"] not in self.allowed_tokens.values():
                self.send_json({"error": "synthetic unauthorized"}, 401)
                return
            text = self.response_text(observed["text"])
            mode = self.response_mode(observed["text"])
            if mode == "failed":
                events = [{"type": "response.failed", "response": {"id": "resp_test_failed", "status": "failed", "error": {"code": "server_error", "message": "synthetic provider failure"}}}]
            elif mode == "cancelled":
                events = [{"type": "response.created", "response": {"id": "resp_test_cancelled", "status": "in_progress"}}, {"type": "response.cancelled", "response": {"id": "resp_test_cancelled", "status": "cancelled"}}]
            elif mode == "truncated":
                events = [{"type": "response.created", "response": {"id": "resp_test_truncated", "status": "in_progress"}}, {"type": "response.output_text.delta", "delta": "partial test answer"}]
            else:
                response = {
                    "id": "resp_test_completed", "object": "response", "status": "completed",
                    "model": observed["model"],
                    "output": [{"id": "msg_test", "type": "message", "role": "assistant", "status": "completed",
                                "content": [{"type": "output_text", "text": text, "annotations": []}]}],
                    "usage": {"input_tokens": 2, "output_tokens": max(1, len(text) // 4), "total_tokens": max(3, len(text) // 4 + 2)},
                }
                item = response["output"][0]
                events = [
                    {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
                    {"type": "response.output_item.added", "output_index": 0, "item": {**item, "content": []}},
                    {"type": "response.content_part.added", "output_index": 0, "content_index": 0, "part": {"type": "output_text", "text": "", "annotations": []}},
                    {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": text},
                    {"type": "response.output_item.done", "output_index": 0, "item": item},
                    {"type": "response.completed", "response": response},
                ]
            stream = "".join("data: " + json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n\n" for event in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(stream)))
            self.end_headers()
            self.wfile.write(stream)
            return
        if self.path == "/v1/chat/completions":
            authorization = self.headers.get("Authorization")
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                payload = {}
            with self.lock:
                self.records["api"].append({"authorization": authorization, "model": payload.get("model")})
            if authorization != "Bearer " + self.api_key:
                self.send_json({"error": "unexpected virtual API credential"}, 401)
                return
            content = json.dumps({"actions": [{"type": "feeding", "data": {"type": "formula", "amountMl": 60}}]}, ensure_ascii=False)
            self.send_json({"id": "chatcmpl_test_api", "model": payload.get("model"), "choices": [{"message": {"role": "assistant", "content": content}}]})
            return
        with self.lock:
            self.records["unexpected"].append({"method": "POST", "path": self.path})
        self.send_json({"error": "unexpected virtual provider request"}, 404)

    @staticmethod
    def response_mode(text: str) -> str:
        for mode in ("failed", "cancelled", "truncated"):
            if "test_gpt_mode_" + mode in text:
                return mode
        return "completed"

    @staticmethod
    def response_text(text: str) -> str:
        if "test_gpt_features_voice_sync" in text:
            return "test_gpt_features_voice_reply"
        if "test_gpt_features_record_parse" in text or "test_gpt_mode_" in text:
            return json.dumps({"actions": [{"type": "feeding", "data": {"type": "formula", "amountMl": 90}}]}, ensure_ascii=False)
        if "nutrition" in text.lower() or "成分表" in text:
            return json.dumps({
                "type": "formula", "brand": "test_brand", "name": "test_formula", "stage": 1,
                "dosageForm": "drops", "unitName": "滴", "defaultDose": 1,
                "scoopWeightG": 4.3, "waterPerScoopMl": 30, "reconstitutionRatio": 0.135,
                "servingSizeUnit": "per_100g", "nutrients": {"protein": {"amount": 1, "unit": "g"}},
            }, ensure_ascii=False)
        return "test_gpt_features_voice_reply"


def wait_web(child, log, directory):
    for _ in range(120):
        if child.poll() is not None:
            raise RuntimeError("owned standalone exited: " + log_tail(log, directory))
        try:
            if request(BASE, "GET", "/api/ai/preferences")[0] == 401:
                return child
        except (OSError, ValueError, urllib.error.URLError):
            pass
        time.sleep(0.1)
    child.terminate()
    child.wait(timeout=10)
    raise RuntimeError("owned standalone readiness timed out: " + log_tail(log, directory))


def log_tail(log_path: Path, directory: Path) -> str:
    try:
        value = log_path.read_text(encoding="utf-8", errors="replace")[-6000:]
    except OSError:
        return "no log"
    for name in ("test_virtual_api_key", "test_virtual_access_alpha", "test_virtual_refresh_alpha", "test_virtual_access_beta", "test_virtual_refresh_beta"):
        value = value.replace(name, "<virtual-redacted>")
    return value


def assert_feature_result(status, value, label):
    if status < 200 or status >= 300 or not isinstance(value, dict):
        raise AssertionError(f"{label} did not complete successfully (HTTP {status})")


def mark_default_families_test(api: str, user: dict, owner: str):
    status, result, _ = request(api, "GET", "/api/v1/families", token=user["api_token"])
    if status != 200 or not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise AssertionError("cannot enumerate the owned user's default families")
    for index, family in enumerate(result["data"]):
        if not str(family.get("name", "")).startswith(("test_", "e2e_")):
            name = f"test_gpt_features_default_{owner}_{index}"
            status, renamed, _ = request(api, "PATCH", f"/api/v1/families/{family['id']}", {"name": name}, token=user["api_token"])
            if status != 200 or renamed.get("data", {}).get("name") != name:
                raise AssertionError("could not rename the owned default family to a test-prefixed name")
    return result["data"]


def create_tenant(api: str, user: dict, owner: str):
    status, family_response, _ = request(api, "POST", "/api/v1/families", {
        "name": f"test_gpt_features_family_{owner}", "timeZone": "Asia/Shanghai",
    }, token=user["api_token"])
    if status != 201 or not isinstance(family_response, dict) or not family_response.get("data", {}).get("id"):
        raise AssertionError("failed to create the owned test family")
    family_id = family_response["data"]["id"]
    status, baby_response, _ = request(api, "POST", f"/api/v1/families/{family_id}/babies", {
        "name": f"test_gpt_features_baby_{owner}", "birthDate": "2026-01-15", "gender": "girl",
        "gestationalWeeks": 39, "gestationalDays": 2,
    }, token=user["api_token"])
    if status != 201 or not isinstance(baby_response, dict) or not baby_response.get("data", {}).get("id"):
        raise AssertionError("failed to create the owned test baby")
    return family_id, baby_response["data"]["id"]


def main():
    require_clean_environment()
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--standalone", type=Path, required=True)
    parser.add_argument("--settings-browser", action="store_true", help="exercise seven real settings rows in Chromium with the owned BFF cookie")
    args = parser.parse_args()
    if args.binary.is_symlink() or not args.binary.resolve().is_relative_to(Path("/tmp")) or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        raise RuntimeError("--binary must be an existing regular file resolved inside /tmp")
    standalone = standalone_guard(args.standalone)
    if not __debug__:
        raise RuntimeError("refusing optimized Python: integration assertions must remain enabled")
    with socket.socket() as guard:
        guard.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        guard.bind(("127.0.0.2", 3089))

    owner = secrets.token_hex(8)
    provider = ThreadingHTTPServer(("127.0.0.1", 0), VirtualProvider)
    provider.daemon_threads = True
    provider_url = f"http://127.0.0.1:{provider.server_port}"
    VirtualProvider.records = {"models": [], "refresh": [], "responses": [], "api": [], "unexpected": []}
    VirtualProvider.allowed_tokens = {
        "test_virtual_refresh_alpha": "Bearer test_virtual_access_alpha_refreshed",
        "test_virtual_refresh_beta": "Bearer test_virtual_access_beta_refreshed",
    }
    VirtualProvider.api_key = "test_virtual_api_key"
    VirtualProvider.profile_models = [
        {"slug": "test-gpt-text", "display_name": "Test GPT Text", "visibility": "list", "input_modalities": ["text"]},
        {"slug": "test-gpt-vision", "display_name": "Test GPT Vision", "visibility": "list", "input_modalities": ["text", "image"]},
    ]
    threading.Thread(target=provider.serve_forever, daemon=True).start()

    owned = load_owned_environment()()
    web = None
    with tempfile.TemporaryDirectory(prefix="test_gpt_features_", dir="/tmp") as temporary:
        directory = Path(temporary)
        log_path = directory / "web.log"
        log = log_path.open("w+", encoding="utf-8")
        blocked_log = directory / "blocked-fetches.jsonl"
        preload = directory / "test-fetch.mjs"
        make_preload(preload, blocked_log)
        process = None
        sidecar_process = None
        try:
            owned.start()
            main_api = owned.serve(args.binary)
            settings_api = owned.serve(args.binary)
            sidecar_process = owned.processes[-1]

            alpha = api_user(main_api, owner, "alpha")
            beta = api_user(main_api, owner, "beta")
            mark_default_families_test(main_api, alpha, owner + "_alpha")
            mark_default_families_test(main_api, beta, owner + "_beta")
            _family_id, _baby_id = create_tenant(main_api, alpha, owner)
            if not all(re.fullmatch(r"[0-9a-f-]{36}", user["id"]) for user in (alpha, beta)):
                raise RuntimeError("owned Go users did not have UUID principals")

            profile_file = directory / "profiles.json"
            profile_file.write_text(json.dumps({"activeProfile": "test_api_primary", "profiles": {
                "test_api_primary": {
                    "name": "test_api_primary", "baseUrl": provider_url + "/v1", "apiKey": VirtualProvider.api_key,
                    "model": "test-api-text", "visionModel": "test-api-vision",
                },
            }}), encoding="utf-8")
            profile_file.chmod(0o600)
            plan_file = directory / "chatgpt-plan.json"
            virtual_profiles = []
            for label, user in (("alpha", alpha), ("beta", beta)):
                virtual_profiles.append({
                    "id": f"test.gpt.profile.{label}", "owner": user["id"], "clientId": f"oaiapp_test_{label}",
                    "sub": f"test_openai_subject_{label}", "email": f"test_gpt_{label}@example.invalid",
                    "name": f"test_gpt_{label}", "accessToken": f"test_virtual_access_{label}",
                    "refreshToken": f"test_virtual_refresh_{label}", "expiresAt": int(time.time() * 1000) + 5000,
                    "scopes": ["openid", "profile", "email", "offline_access", "resource.invoke", "chatgpt.tokens.use.direct"],
                })
            plan_file.write_text(json.dumps({"version": 1, "hostId": "urn:uuid:" + str(uuid.uuid4()), "profiles": virtual_profiles}), encoding="utf-8")
            plan_file.chmod(0o600)
            assert plan_file.stat().st_mode & 0o777 == 0o600

            never_open_db = directory / "dev_test.db"
            local_preferences = directory / "llm-preferences.json"
            runtime_env = {
                "PATH": "/usr/bin:/bin", "HOME": str(directory), "NODE_ENV": "production",
                "HOSTNAME": "127.0.0.2", "PORT": "3089", "GROWDESK_ENV": "test",
                "GROWDESK_ENABLED": "true", "GROWDESK_BACKEND": "go", "GROWDESK_API_URL": main_api,
                "GROWDESK_AI_SETTINGS_API_URL": settings_api, "GROWDESK_WEB_ORIGIN": BASE,
                "APP_URL": BASE, "NEXT_PUBLIC_APP_URL": BASE, "PUBLIC_BASE_URL": BASE,
                "JWT_SECRET": "test_virtual_" + secrets.token_hex(32),
                "DATABASE_URL": "file:" + str(never_open_db),
                "LLM_PROFILES_FILE": str(profile_file), "CHATGPT_PLAN_FILE": str(plan_file),
                "LLM_PREFERENCES_FILE": str(local_preferences), "CHATGPT_CALLBACK_PORT": "0",
                "GROWDESK_TEST_PROVIDER_URL": provider_url,
                "GROWDESK_TEST_BLOCKED_FETCH_LOG": str(blocked_log),
                "NEXT_TELEMETRY_DISABLED": "1",
            }

            def start_web():
                nonlocal web
                web = subprocess.Popen(
                    ["node", "--import", str(preload), str(standalone / "server.js")],
                    cwd=standalone, env=runtime_env, stdout=log, stderr=log, start_new_session=True,
                )
                return wait_web(web, log_path, directory)

            process = start_web()
            cookies = [bff_cookie(alpha["username"], alpha["password"]), bff_cookie(beta["username"], beta["password"])]
            alpha_cookie, beta_cookie = cookies
            expect(BASE, "GET", "/api/ai/preferences", 401)
            prefs, _ = expect(BASE, "GET", "/api/ai/preferences", 200, cookie=alpha_cookie)
            safe_snapshot = json.dumps(prefs, ensure_ascii=False)
            assert prefs["data"]["preferences"] == []
            assert not any(secret in safe_snapshot for secret in ("apiKey", "baseUrl", "test_virtual_api_key", "accessToken", "refreshToken", "test_virtual_access_"))
            print("PASS real BFF cookie resolves the registered Go principal and returns only safe provider catalog", flush=True)

            status, chatgpt_status, _ = request(BASE, "GET", "/api/ai/chatgpt", cookie=alpha_cookie)
            assert status == 200
            assert {profile["id"] for profile in chatgpt_status["profiles"]} == {"test.gpt.profile.alpha"}
            assert "test.gpt.profile.beta" not in json.dumps(chatgpt_status)
            catalog, _ = expect(BASE, "GET", "/api/ai/chatgpt?profile_id=test.gpt.profile.alpha", 200, cookie=alpha_cookie)
            assert {model["id"] for model in catalog["models"]} == {"test-gpt-text", "test-gpt-vision"}
            assert VirtualProvider.records["refresh"] == [{"grant_type": "refresh_token", "refresh_token": "test_virtual_refresh_alpha"}]
            assert VirtualProvider.records["models"][-1]["authorization"] == "Bearer test_virtual_access_alpha_refreshed"
            foreign_status, foreign, _ = request(BASE, "GET", "/api/ai/chatgpt?profile_id=test.gpt.profile.alpha", cookie=beta_cookie)
            assert foreign_status == 400 and foreign.get("error") == "chatgpt_not_connected", foreign
            print("PASS virtual ChatGPT token refresh, model catalog modalities, and profile owner isolation", flush=True)

            selections = [
                {"feature": "record_parse", "source": "chatgpt", "profileId": "test.gpt.profile.alpha", "modelId": "test-gpt-text"},
                {"feature": "nutrition_parse", "source": "chatgpt", "profileId": "test.gpt.profile.alpha", "modelId": "test-gpt-vision"},
                {"feature": "voice", "source": "chatgpt", "profileId": "test.gpt.profile.alpha", "modelId": "test-gpt-text"},
            ]
            for selection in selections:
                expect(BASE, "PUT", "/api/ai/preferences", 200, selection, cookie=alpha_cookie)
            saved, _ = expect(BASE, "GET", "/api/ai/preferences", 200, cookie=alpha_cookie)
            assert sorted(saved["data"]["preferences"], key=lambda row: row["feature"]) == sorted(selections, key=lambda row: row["feature"])
            beta_saved, _ = expect(BASE, "GET", "/api/ai/preferences", 200, cookie=beta_cookie)
            assert beta_saved["data"]["preferences"] == []

            expect(BASE, "PUT", "/api/ai/preferences", 400, {**selections[0], "modelId": "test-gpt-unknown"}, cookie=alpha_cookie)
            expect(BASE, "PUT", "/api/ai/preferences", 400, {**selections[1], "modelId": "test-gpt-text"}, cookie=alpha_cookie)
            expect(BASE, "PUT", "/api/ai/preferences", 400, {**selections[0], "profileId": "test.gpt.profile.beta"}, cookie=alpha_cookie)
            expect(BASE, "PUT", "/api/ai/preferences", 400, {**selections[0], "profileId": "test.gpt.profile.alpha", "userId": beta["id"]}, cookie=alpha_cookie)
            print("PASS PostgreSQL-backed non-chat selections persist per owner; invalid, cross-owner and image-incompatible choices reject", flush=True)

            expected_db = {
                row["feature"] + "|" + row["source"] + "|" + row["profileId"] + "|" + row["modelId"]
                for row in selections
            }
            sql_rows = owned.sql(
                "SELECT feature||'|'||source||'|'||profile_id||'|'||model_id FROM public.llm_preferences "
                f"WHERE user_id='{alpha['id']}' ORDER BY feature;"
            ).splitlines()
            assert set(sql_rows) == expected_db, sql_rows
            assert owned.sql(f"SELECT count(*) FROM public.llm_preferences WHERE user_id='{beta['id']}';") == "0"
            print("PASS exact selections belong to the authenticated test user in the owned PostgreSQL database", flush=True)

            before_responses = len(VirtualProvider.records["responses"])
            record_body = {"text": "test_gpt_features_record_parse 请记录配方奶90ml", "contextType": "feeding"}
            record_status, record_result, _ = request(BASE, "POST", "/api/ai/parse-record", record_body, cookie=alpha_cookie)
            assert_feature_result(record_status, record_result, "record_parse")
            assert record_result.get("actions") and record_result["actions"][0].get("type") == "feeding", record_result
            assert record_result.get("llm", {}).get("model") == "test-gpt-text", record_result.get("llm")
            assert len(VirtualProvider.records["responses"]) == before_responses + 1
            record_provider = VirtualProvider.records["responses"][-1]
            assert record_provider["model"] == "test-gpt-text" and record_provider["authorization"] == "Bearer test_virtual_access_alpha_refreshed"
            assert not VirtualProvider.records["api"], "record_parse silently fell back to the API profile"
            print("PASS actual record_parse JSON action uses the selected ChatGPT Responses stream", flush=True)

            # A tiny synthetic PNG exercises the real image parser without any
            # filesystem upload, object storage, or real medical/business data.
            image = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489")
            image_body = {"imageBase64": base64.b64encode(image).decode("ascii"), "mime": "image/png"}
            nutrition_status, nutrition, _ = request(BASE, "POST", "/api/ai/parse-nutrition", image_body, cookie=alpha_cookie)
            assert_feature_result(nutrition_status, nutrition, "nutrition_parse image")
            assert nutrition.get("success") is True and nutrition.get("parsed", {}).get("brand") == "test_brand", nutrition
            nutrition_provider = VirtualProvider.records["responses"][-1]
            assert nutrition_provider["model"] == "test-gpt-vision" and nutrition_provider["authorization"] == "Bearer test_virtual_access_alpha_refreshed"
            assert "data:image/png;base64," in nutrition_provider["text"] and base64.b64encode(image).decode("ascii") in nutrition_provider["text"]
            assert not VirtualProvider.records["api"], "nutrition_parse silently fell back to the API profile"
            print("PASS actual nutrition image is sent to the selected vision-capable ChatGPT model", flush=True)

            voice_status, voice, _ = request(BASE, "POST", "/api/agent/voice", {
                "text": "test_gpt_features_voice_sync 请回答一个合成测试问题", "timeoutMs": 0, "asyncPush": False,
            }, cookie=alpha_cookie)
            assert_feature_result(voice_status, voice, "voice sync")
            assert voice.get("success") is True and voice.get("async") is False, voice
            assert "test_gpt_features_voice_reply" in voice.get("reply", ""), voice
            assert VirtualProvider.records["responses"][-1]["model"] == "test-gpt-text"
            assert not VirtualProvider.records["api"], "voice silently fell back to the API profile"
            print("PASS voice executes synchronously with timeoutMs=0 and asyncPush=false", flush=True)

            for mode in ("failed", "cancelled", "truncated"):
                status, value, _ = request(BASE, "POST", "/api/ai/parse-record", {
                    "text": "test_gpt_mode_" + mode, "contextType": "feeding",
                }, cookie=alpha_cookie)
                assert 400 <= status < 600, f"{mode} provider stream was presented as success: {status} {value}"
                assert len(VirtualProvider.records["api"]) == 0, f"{mode} response fell back to API profile"
            print("PASS provider failed, cancelled and truncated streams stay non-success and never fall back", flush=True)

            api_selection = {"feature": "record_parse", "source": "api", "profileId": "test_api_primary", "modelId": "test-api-text"}
            expect(BASE, "PUT", "/api/ai/preferences", 200, api_selection, cookie=beta_cookie)
            api_status, api_result, _ = request(BASE, "POST", "/api/ai/parse-record", {
                "text": "test_gpt_features_api_user_beta record parse", "contextType": "feeding",
            }, cookie=beta_cookie)
            assert_feature_result(api_status, api_result, "API-backed record_parse for second owner")
            assert api_result.get("actions") and api_result["actions"][0].get("type") == "feeding", api_result
            assert len(VirtualProvider.records["api"]) == 1
            assert VirtualProvider.records["api"][0] == {"authorization": "Bearer " + VirtualProvider.api_key, "model": "test-api-text"}
            assert len(VirtualProvider.records["responses"]) == before_responses + 6
            beta_again, _ = expect(BASE, "GET", "/api/ai/preferences", 200, cookie=beta_cookie)
            assert beta_again["data"]["preferences"] == [api_selection]
            alpha_again, _ = expect(BASE, "GET", "/api/ai/preferences", 200, cookie=alpha_cookie)
            assert sorted(alpha_again["data"]["preferences"], key=lambda row: row["feature"]) == sorted(selections, key=lambda row: row["feature"])
            print("PASS second owner continues through its own API profile while first owner's ChatGPT choices remain isolated", flush=True)

            os.killpg(process.pid, signal.SIGTERM)
            stopped = process.wait(timeout=10)
            assert stopped in (0, -signal.SIGTERM, 128 + signal.SIGTERM), f"unexpected Next shutdown status: {stopped}"
            process = start_web()
            restored, _ = expect(BASE, "GET", "/api/ai/preferences", 200, cookie=alpha_cookie)
            assert sorted(restored["data"]["preferences"], key=lambda row: row["feature"]) == sorted(selections, key=lambda row: row["feature"])
            restored_beta, _ = expect(BASE, "GET", "/api/ai/preferences", 200, cookie=beta_cookie)
            assert restored_beta["data"]["preferences"] == [api_selection]
            print("PASS actual Next OS restart restores per-owner preferences via persistent PG and BFF sessions", flush=True)

            if args.settings_browser:
                browser_script = ROOT / "scripts/test-gpt-features-browser.cjs"
                if not browser_script.is_file():
                    raise RuntimeError("--settings-browser requires scripts/test-gpt-features-browser.cjs")
                screenshot_directory = Path("/tmp/growdesk-gpt-features-screenshots-20261023")
                browser_input = {"base": BASE, "cookie": alpha_cookie, "screenshotDirectory": str(screenshot_directory)}
                subprocess.run(
                    ["node", str(browser_script)], input=json.dumps(browser_input), text=True, check=True,
                    env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp")},
                )
                browser_result, _ = expect(BASE, "GET", "/api/ai/preferences", 200, cookie=alpha_cookie)
                by_feature = {row["feature"]: row for row in browser_result["data"]["preferences"]}
                expected_features = {"daily_summary", "tips", "record_parse", "nutrition_parse", "growth_ocr", "medical_ocr", "voice"}
                assert set(by_feature) == expected_features, by_feature
                assert all(row["source"] == "chatgpt" and row["profileId"] == "test.gpt.profile.alpha" for row in by_feature.values())
                for feature in ("nutrition_parse", "growth_ocr", "medical_ocr"):
                    assert by_feature[feature]["modelId"] == "test-gpt-vision", by_feature[feature]
                assert beta_again["data"]["preferences"] == [api_selection]
                print("PASS Chromium settings page saved seven ChatGPT feature rows and restored them after reload", flush=True)

            sidecar_process.terminate()
            sidecar_process.wait(timeout=10)
            status, _, _ = request(BASE, "GET", "/api/ai/preferences", cookie=alpha_cookie)
            assert status in (502, 503, 504), f"settings API outage unexpectedly succeeded: HTTP {status}"
            status, _, _ = request(BASE, "POST", "/api/ai/parse-record", record_body, cookie=alpha_cookie)
            assert status in (502, 503, 504), f"feature preference API outage unexpectedly succeeded: HTTP {status}"
            assert len(VirtualProvider.records["api"]) == 1, "BFF failure silently fell back to the API model"
            assert not never_open_db.exists(), "legacy SQLite sentinel was opened"
            assert not local_preferences.exists(), "local preference fallback was used"
            assert not blocked_log.exists() or not blocked_log.read_text(encoding="utf-8").strip(), "a non-loopback fetch/socket was blocked"
            assert not VirtualProvider.records["unexpected"], VirtualProvider.records["unexpected"]
            print("PASS shared preference outage fails closed without SQLite/local/API fallback or external network", flush=True)
        finally:
            if process and process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=10)
            owned.close()
            provider.shutdown()
            provider.server_close()
            log.close()

    print("PASS owned PostgreSQL/Redis, Go APIs, Next process, virtual provider and test tenant were removed", flush=True)


if __name__ == "__main__":
    main()
