#!/usr/bin/env python3
"""Real standalone BFF + two Go processes + owned PG; external LLM is loopback.

Run under env -i. Never accepts a live endpoint or reads a production config.
"""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
BASE = 'http://127.0.0.2:3089'
spec = importlib.util.spec_from_file_location('owned', ROOT / 'scripts/go-integration.py')
owned_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(owned_module)


def request(base, method, path, body=None, cookie=None, token=None, origin=True):
    headers = {'Accept': 'application/json'}
    if origin: headers['Origin'] = BASE
    if cookie: headers['Cookie'] = cookie
    if token: headers['Authorization'] = 'Bearer ' + token
    data = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(body).encode()
    try:
        response = urllib.request.urlopen(urllib.request.Request(base + path, data, headers, method=method), timeout=15)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        value = json.load(response)
        return response.status, value, response.headers


def expect(status, *args, **kwargs):
    actual, value, headers = request(*args, **kwargs)
    if actual != status:
        raise AssertionError(f'{args[1:3]} expected {status}, got {actual}')
    return value, headers


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--binary', type=Path, required=True)
    parser.add_argument('--standalone', type=Path, required=True)
    parser.add_argument('--settings-browser', action='store_true', help='check unified settings with the owned BFF session in Chromium')
    args = parser.parse_args()
    if not args.binary.resolve().is_relative_to('/tmp') or not args.standalone.resolve().is_relative_to('/tmp'):
        raise RuntimeError('Only explicit /tmp candidates are accepted')
    if any(k.startswith(('DATABASE', 'GROWDESK', 'AI_', 'OPENAI', 'ANTHROPIC', 'AWS_')) for k in os.environ):
        raise RuntimeError('Run with env -i; inherited service configuration is forbidden')
    with socket.socket() as guard:
        guard.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        guard.bind(('127.0.0.2', 3089))
    observed = []
    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            observed.append((value['model'], self.headers['Authorization']))
            raw = json.dumps({'model': value['model'], 'choices': [{'message': {'content': '{"actions":[]}'}}]}).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers(); self.wfile.write(raw)
    provider = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    owned = owned_module.OwnedEnvironment()
    process = None
    with tempfile.TemporaryDirectory(prefix='test_llm_web_') as temporary:
        directory = Path(temporary)
        log = (directory / 'web.log').open('w+')
        try:
            owned.start()
            main_api = owned.serve(args.binary)
            sidecar = owned.serve(args.binary)
            sidecar_process = owned.processes[-1]
            profile_file = directory / 'profiles.json'
            profile_file.write_text(json.dumps({'activeProfile': 'test_fast', 'profiles': {
                profile: {'name': profile, 'baseUrl': f'http://127.0.0.1:{provider.server_port}/v1',
                    'apiKey': 'test_virtual_' + profile, 'model': model, 'visionModel': model + '-vision'}
                for profile, model in [('test_fast', 'test-fast'), ('test_other', 'test-other')]
            }}))
            runtime_env = {'PATH': '/usr/bin:/bin', 'HOME': str(directory), 'NODE_ENV': 'production',
                'HOSTNAME': '127.0.0.2', 'PORT': '3089', 'GROWDESK_ENV': 'test',
                'GROWDESK_ENABLED': 'true', 'GROWDESK_BACKEND': 'go', 'GROWDESK_API_URL': main_api,
                'GROWDESK_AI_SETTINGS_API_URL': sidecar, 'GROWDESK_WEB_ORIGIN': BASE,
                'APP_URL': BASE, 'NEXT_PUBLIC_APP_URL': BASE, 'PUBLIC_BASE_URL': BASE,
                'JWT_SECRET': 'test_virtual_' + secrets.token_hex(32),
                'DATABASE_URL': 'file:' + str(directory / 'dev_test.db'),
                'LLM_PROFILES_FILE': str(profile_file), 'CHATGPT_PLAN_FILE': str(directory / 'chatgpt.json'),
                'NEXT_TELEMETRY_DISABLED': '1'}
            def start_web():
                child = subprocess.Popen(['node', str(args.standalone.resolve() / 'server.js')],
                    cwd=args.standalone, env=runtime_env, stdout=log, stderr=log, start_new_session=True)
                for _ in range(100):
                    if child.poll() is not None: raise RuntimeError('Owned standalone exited')
                    try:
                        if request(BASE, 'GET', '/api/ai/preferences')[0] == 401: return child
                    except (OSError, ValueError): pass
                    time.sleep(.1)
                child.terminate(); child.wait(timeout=10)
                raise RuntimeError('Owned standalone not ready')
            process = start_web()
            cookies = []
            for suffix in ['alpha', 'beta']:
                username = 'test_llm_web_' + owned.owner + '_' + suffix
                password = 'test_password_' + secrets.token_hex(12)
                expect(201, main_api, 'POST', '/api/v1/auth/register', {
                    'username': username, 'password': password, 'displayName': 'test_' + suffix,
                    'deviceLabel': 'test_llm_web'})
                _, headers = expect(200, BASE, 'POST', '/api/auth/login', {'username': username, 'password': password})
                cookie = '; '.join(h.split(';')[0] for h in headers.get_all('Set-Cookie', []) if not h.split(';')[0].endswith('='))
                assert cookie
                cookies.append(cookie)
            data, _ = expect(200, BASE, 'GET', '/api/ai/preferences', cookie=cookies[0])
            assert {p['id'] for p in data['data']['profiles']} == {'test_fast', 'test_other'}
            assert not any(word in json.dumps(data) for word in ['apiKey', 'baseUrl', 'test_virtual_'])
            print('PASS real BFF cookie identity and explicit safe profile catalog', flush=True)
            selections = [dict(feature=feature, source='api', profileId=profile, modelId=model) for feature, profile, model in [
                ('chat', 'test_fast', 'test-fast'), ('daily_summary', 'test_other', 'test-other'),
                ('record_parse', 'test_other', 'test-other'), ('voice', 'test_fast', 'test-fast'),
                ('medical_ocr', 'test_other', 'test-other-vision')]]
            with ThreadPoolExecutor(max_workers=5) as pool:
                list(pool.map(lambda value: expect(200, BASE, 'PUT', '/api/ai/preferences', value, cookie=cookies[0]), selections))
            data, _ = expect(200, BASE, 'GET', '/api/ai/preferences', cookie=cookies[0])
            assert sorted(data['data']['preferences'], key=lambda v: v['feature']) == sorted(selections, key=lambda v: v['feature'])
            other, _ = expect(200, BASE, 'GET', '/api/ai/preferences', cookie=cookies[1])
            assert other['data']['preferences'] == []
            expect(403, BASE, 'PUT', '/api/ai/preferences', selections[0], cookie=cookies[0], origin=False)
            expect(400, BASE, 'PUT', '/api/ai/preferences', {**selections[0], 'userId': 'test_spoof'}, cookie=cookies[0])
            expect(400, BASE, 'PUT', '/api/ai/preferences', {**selections[0], 'modelId': 'test_unknown'}, cookie=cookies[0])
            print('PASS concurrent per-feature choices, account isolation, CSRF and selection validation', flush=True)
            expect(200, BASE, 'POST', '/api/ai/parse-record', {'text': 'test_record'}, cookie=cookies[0])
            expect(200, BASE, 'POST', '/api/ai/parse-record', {'text': 'test_record'}, cookie=cookies[1])
            assert observed == [('test-other', 'Bearer test_virtual_test_other'), ('test-fast', 'Bearer test_virtual_test_fast')]
            print('PASS actual stored task model and matching credential reach only the loopback provider', flush=True)
            if args.settings_browser:
                browser_input = {'base': BASE, 'cookie': cookies[0],
                    'screenshotDirectory': '/tmp/growdesk-unified-settings-screenshots-20261023'}
                subprocess.run(['node', str(ROOT / 'scripts/test-unified-settings-browser.cjs')],
                    input=json.dumps(browser_input), text=True,
                    env={'PATH': '/usr/bin:/bin', 'HOME': '/home/ubuntu'}, check=True)
            os.killpg(process.pid, signal.SIGTERM)
            stopped = process.wait(timeout=10)
            # Next's installed signal handler exits 128+SIGTERM; without a
            # handler Unix reports -SIGTERM. Both prove this process stopped.
            assert stopped in (0, -signal.SIGTERM, 128 + signal.SIGTERM), f'unexpected shutdown status: {stopped}'
            process = start_web()
            data, _ = expect(200, BASE, 'GET', '/api/ai/preferences', cookie=cookies[0])
            assert len(data['data']['preferences']) == 5
            print('PASS standalone OS restart restores saved choices through the original BFF cookie', flush=True)
            sidecar_process.terminate(); sidecar_process.wait(timeout=10)
            status, _, _ = request(BASE, 'GET', '/api/ai/preferences', cookie=cookies[0])
            assert status in (502, 503, 504), status
            assert not (directory / 'dev_test.db').exists()
            assert not (args.standalone / '.data/llm-preferences.json').exists()
            print('PASS settings runtime failure does not fall back to another runtime or SQLite/file state', flush=True)
        finally:
            if process and process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM); process.wait(timeout=10)
            owned.close(); provider.shutdown(); provider.server_close(); log.close()
    print('PASS owned containers, processes and temporary test identities removed', flush=True)


if __name__ == '__main__': main()
