#!/usr/bin/env python3
"""MCP/OAuth protocol regression using owned PG/Redis and an isolated Web copy.

No live URL, credential file, production database or real provider is accepted.
The Web listener is exclusively created by this run on 127.0.0.1:3089.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT.parent / 'baby_panel_for_cecilia'
WEB_HOST = '127.0.0.2'
WEB_BASE = f'http://{WEB_HOST}:3089'
SPEC = importlib.util.spec_from_file_location('owned_mcp_runtime', ROOT / 'scripts/go-integration.py')
assert SPEC and SPEC.loader
OWNED = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OWNED)


def stage_web(destination: Path) -> None:
    files = subprocess.check_output(['git', 'ls-files', '-c', '-o', '--exclude-standard', '-z'], cwd=WEB).decode().split('\0')
    root_names = {'package.json', 'package-lock.json', 'tsconfig.json', 'next.config.ts', 'next-env.d.ts', 'postcss.config.mjs', 'tailwind.config.ts'}
    folders = {'app', 'components', 'hooks', 'lib', 'stores', 'types', 'styles', 'public', 'data', 'tests'}
    references = {'01_sources.json', '02_vaccines.json', '03_milestones.json', '04_foods.json', '05_books.json', '06_activities.json'}
    for name in sorted(set(files)):
        if not name:
            continue
        relative = Path(name)
        if any(part.startswith('.env') or part in {'node_modules', 'backups', '.data', '.git'} for part in relative.parts):
            continue
        if relative.name == 'llm-profiles.json' or relative.suffix in {'.db', '.pem', '.key'}:
            continue
        if name.startswith('public/uploads/') or (name.startswith('data/') and relative.name not in references):
            continue
        if name not in root_names and relative.parts[0] not in folders:
            continue
        source = WEB / relative
        if not source.is_file() or source.is_symlink():
            continue
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    generated = WEB / 'generated/prisma'
    if generated.is_dir():
        shutil.copytree(generated, destination / 'generated/prisma')
    (destination / 'node_modules').symlink_to(WEB / 'node_modules', target_is_directory=True)


class Client:
    def __init__(self, base: str):
        if base != WEB_BASE and not base.startswith('http://127.0.0.1:'):
            raise RuntimeError('Only owned loopback endpoints are allowed')
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, method, path, body=None, *, token=None, headers=None, status=200, form=False):
        if not path.startswith('/') or path.startswith('//'):
            raise RuntimeError('Only relative endpoint paths are allowed')
        hdr = {'Accept': 'application/json', **(headers or {})}
        if token:
            hdr['Authorization'] = 'Bearer ' + token
        data = None
        if body is not None:
            hdr['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
            data = urllib.parse.urlencode(body).encode() if form else json.dumps(body, ensure_ascii=False).encode()
        request = urllib.request.Request(self.base + path, data=data, headers=hdr, method=method)
        try:
            response = self.opener.open(request, timeout=90)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            raw = response.read(8 * 1024 * 1024)
            try:
                if not raw and path == '/oauth/revoke' and response.status == 200:
                    value = {}
                elif 'text/event-stream' in response.headers.get('Content-Type', ''):
                    frames = [json.loads(line[5:].strip()) for line in raw.decode().splitlines() if line.startswith('data:')]
                    assert len(frames) == 1, 'Each stateless MCP request must return exactly one result'
                    value = frames[0]
                else:
                    value = json.loads(raw)
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise AssertionError(f'{method} {path.split("?")[0]}: non-JSON response status {response.status}') from None
            if response.status != status:
                error = value.get('error') if isinstance(value, dict) else None
                code = error.get('code') if isinstance(error, dict) else error
                raise AssertionError(f'{method} {path.split("?")[0]}: expected {status}, got {response.status}; {code}')
            return value, response.headers

    def rpc(self, method, params, token, *, request_id=None):
        body = {'jsonrpc': '2.0', 'id': request_id or secrets.token_hex(8), 'method': method, 'params': params}
        value, _ = self.request('POST', '/mcp', body, token=token)
        if 'error' in value:
            error = value['error']
            raise AssertionError(f'MCP {method}: JSON-RPC error {error.get("code")}')
        return value['result']


def run_cases(api: Client, web: Client, owned, cases, *, legacy_public_client=False, usage_dashboard=False, report_directory=None):
    def passed(label):
        cases.append(label)
        print('PASS ' + label, flush=True)

    metadata, _ = web.request('GET', '/.well-known/oauth-authorization-server')
    resource, _ = web.request('GET', '/.well-known/oauth-protected-resource/mcp')
    assert metadata['issuer'] == WEB_BASE
    assert resource['resource'] == WEB_BASE + '/mcp'
    assert metadata['code_challenge_methods_supported'] == ['S256']
    denied, challenge = web.request('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'}, status=401)
    assert 'resource_metadata' in challenge.get('www-authenticate', '')
    passed('public discovery and unauthenticated Bearer challenge reach repaired MCP route')

    username = 'test_mcp_web_' + owned.owner
    password = 'test_password_' + secrets.token_hex(12)
    account, _ = api.request('POST', '/api/v1/auth/register', {'username': username, 'password': password, 'displayName': 'test_mcp_web_user', 'deviceLabel': 'test_mcp'}, status=201)
    app_token = account['data']['accessToken']
    families, _ = api.request('GET', '/api/v1/families', token=app_token)
    family_id = families['data'][0]['id']
    baby, _ = api.request('POST', f'/api/v1/families/{family_id}/babies', {'name': 'test_mcp_baby_' + owned.owner, 'birthDate': '2026-01-01', 'gender': 'girl'}, token=app_token, status=201)
    baby_id = baby['data']['id']
    outsider, _ = api.request('POST', '/api/v1/auth/register', {'username': 'test_mcp_other_' + owned.owner, 'password': password, 'displayName': 'test_mcp_other', 'deviceLabel': 'test_mcp'}, status=201)
    outsider_token = outsider['data']['accessToken']

    registered, _ = web.request('POST', '/oauth/register', {'client_name': 'test_mcp_client_' + owned.owner, 'redirect_uris': ['https://client.invalid.test/callback'], 'grant_types': ['authorization_code', 'refresh_token'], 'response_types': ['code'], 'token_endpoint_auth_method': 'none', 'scope': 'baby:read baby:write'}, status=201)
    client_id = registered['client_id']
    if legacy_public_client:
        client_id = 'dcr_' + secrets.token_hex(16)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    auth = {'clientId': client_id, 'redirectUri': 'https://client.invalid.test/callback', 'scope': 'baby:read baby:write', 'codeChallenge': challenge, 'codeChallengeMethod': 'S256', 'resource': WEB_BASE + '/mcp', 'babyId': baby_id}

    consent_query = urllib.parse.urlencode({'client_id': client_id, 'redirect_uri': auth['redirectUri'], 'response_type': 'code', 'scope': auth['scope'], 'code_challenge': challenge, 'code_challenge_method': 'S256', 'resource': auth['resource']})
    if legacy_public_client:
        unknown, _ = web.request('GET', '/api/oauth/authorize?' + consent_query, status=400)
        assert unknown['error'] == 'invalid_client'
        with tempfile.TemporaryDirectory(prefix='test_mcp_legacy_restore_') as temporary:
            source = Path(temporary) / 'trusted-public-fixture.json'
            source.write_text(json.dumps({'client_id': client_id, 'client_name': 'test_mcp_legacy_client_' + owned.owner, 'redirect_uris': [auth['redirectUri']], 'scope': 'baby:read baby:write app:read app:write', 'token_endpoint_auth_method': 'none', 'is_dynamic': True, 'created_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 60))}))
            subprocess.run(['node', str(ROOT / 'scripts/restore-mcp-public-client.mjs'), '--source', str(source), '--client-id', client_id, '--environment', 'test'], cwd=ROOT, env=owned.env, check=True, capture_output=True)
        passed('cached legacy client fails before recovery and trusted same-ID restoration enables the existing Web consent URL')
    consent, _ = web.request('GET', '/api/oauth/authorize?' + consent_query)
    assert consent['authenticated'] is False
    authorized, cookie_headers = web.request('POST', '/api/oauth/authorize', {**auth, 'state': 'test_state', 'decision': 'allow', 'username': username, 'password': password}, headers={'Origin': WEB_BASE})
    cookies = [value.split(';', 1)[0] for value in cookie_headers.get_all('Set-Cookie', []) if not value.split(';', 1)[0].endswith('=')]
    assert cookies, 'BFF login must issue a session cookie'
    session_headers = {'Origin': WEB_BASE, 'Cookie': '; '.join(cookies)}
    consent, _ = web.request('GET', '/api/oauth/authorize?' + consent_query, headers=session_headers)
    assert consent['authenticated'] is True and any(value['id'] == baby_id for value in consent['babies'])
    redirect = urllib.parse.urlsplit(authorized['redirect_url'])
    query = urllib.parse.parse_qs(redirect.query)
    assert query['state'] == ['test_state']
    code = query['code'][0]
    token_request = {'grant_type': 'authorization_code', 'client_id': client_id, 'code': code, 'redirect_uri': auth['redirectUri'], 'code_verifier': verifier, 'resource': auth['resource']}
    web.request('POST', '/oauth/token', {**token_request, 'code_verifier': 'x' * 64}, status=400, form=True)
    issued, _ = web.request('POST', '/oauth/token', token_request, form=True)
    mcp_token = issued['access_token']
    web.request('POST', '/oauth/token', token_request, status=400, form=True)
    passed('real BFF login, consent, S256 code exchange and one-use replay rejection')

    if usage_dashboard:
        unauthorized, _ = web.request('GET', '/api/mcp/usage', status=401)
        assert 'error' in unauthorized
        web.request('GET', '/api/mcp/usage', token=mcp_token, status=401)
        usage, _ = web.request('GET', '/api/mcp/usage?babyId=' + baby_id, headers=session_headers)
        assert usage['success'] is True
        assert usage['data']['baby'] == {'id': baby_id, 'nickname': baby['data']['name'], 'familyId': family_id, 'familyName': '家庭'}
        assert 'babyInfo' not in usage['data']
        assert all(isinstance(usage['data'][key], list) for key in ['connectedAgents', 'toolUsageRanking', 'dailyActivityTrend', 'recentAuditLogs'])
        selected, _ = web.request('GET', '/api/mcp/usage', headers=session_headers)
        assert selected['data']['baby']['id'] == baby_id
        denied, _ = web.request('GET', '/api/mcp/usage?babyId=test_invalid_baby_id', headers=session_headers, status=400)
        assert denied['success'] is False
        denied, _ = web.request('GET', '/api/mcp/usage?babyId=00000000-0000-4000-8000-000000000001', headers=session_headers, status=404)
        assert denied['success'] is False
        # Real outsider baby confirms the BFF preserves the API's tenant denial.
        other_families, _ = api.request('GET', '/api/v1/families', token=outsider_token)
        other_baby, _ = api.request('POST', '/api/v1/families/' + other_families['data'][0]['id'] + '/babies', {'name': 'test_other_baby_' + owned.owner, 'birthDate': '2026-01-01', 'gender': 'girl'}, token=outsider_token, status=201)
        denied, _ = web.request('GET', '/api/mcp/usage?babyId=' + other_baby['data']['id'], headers=session_headers, status=404)
        assert denied['success'] is False
        passed('usage DTO matches the dashboard and anonymous, MCP bearer and cross-tenant reads fail closed')
        browser_env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'LANG': 'C.UTF-8', 'TZ': 'UTC'}
        browser_input = {'base': WEB_BASE, 'babyId': baby_id, 'nickname': baby['data']['name'], 'cookie': session_headers['Cookie'], 'screenshot': str(report_directory / 'usage-dashboard.png')}
        subprocess.run(['node', str(ROOT / 'scripts/test-mcp-usage-browser.cjs')], input=json.dumps(browser_input), text=True, env=browser_env, check=True)
        passed('Chromium renders the real dashboard with authenticated PG data and refreshes without a render exception')

    api.request('GET', '/api/v1/me', token=mcp_token, status=401)
    api.request('POST', '/api/v1/mcp/oauth/authorize', auth, token=outsider_token, status=403)
    passed('MCP token cannot authenticate app API and another user cannot authorize the baby')

    init = web.rpc('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'test_mcp_client', 'version': '1'}}, mcp_token)
    assert init['capabilities'].get('tools') is not None
    stream_init, stream_headers = web.request('POST', '/mcp', {'jsonrpc': '2.0', 'id': 'test_sse_init', 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'test_mcp_stream', 'version': '1'}}}, token=mcp_token, headers={'Accept': 'application/json, text/event-stream'})
    assert stream_init.get('result', {}).get('capabilities', {}).get('tools') is not None
    assert 'text/event-stream' in stream_headers.get('Content-Type', '')
    listing = web.rpc('tools/list', {}, mcp_token)
    names = {tool['name'] for tool in listing['tools']}
    expected = {'get_current_user', 'get_baby_profile', 'get_feeding_records', 'record_feeding', 'record_baby_events', 'delete_record', 'restore_record', 'create_supplement_product'}
    assert expected <= names and len(names) >= 32, names
    profile = web.rpc('tools/call', {'name': 'get_baby_profile', 'arguments': {}}, mcp_token)
    parsed = json.loads(profile['content'][0]['text'])
    assert parsed['baby']['id'] == baby_id and parsed['baby']['nickname'].startswith('test_')
    passed('MCP SDK initialize, original 32-tool catalogue and real grant-bound baby profile')

    saved = web.rpc('tools/call', {'name': 'record_feeding', 'arguments': {'type': 'formula', 'amountMl': 90, 'timestamp': '2026-10-20T01:00:00Z'}}, mcp_token, request_id='test_stable_feeding_' + owned.owner)
    saved_value = json.loads(saved['content'][0]['text'])
    assert saved_value.get('success') is True, saved_value
    web.rpc('tools/call', {'name': 'record_feeding', 'arguments': {'type': 'formula', 'amountMl': 90, 'timestamp': '2026-10-20T01:00:00Z'}}, mcp_token, request_id='test_stable_feeding_' + owned.owner)
    count = int(owned.sql(f"SELECT count(*) FROM feeding_records WHERE baby_id='{baby_id}' AND deleted_at IS NULL"))
    assert count == 1, count
    fetched = web.rpc('tools/call', {'name': 'get_feeding_records', 'arguments': {'date': '2026-10-20'}}, mcp_token)
    assert '90' in fetched['content'][0]['text']
    passed('real MCP tool write/read and duplicate JSON-RPC id produce only one durable record')

    product_args = {'name': 'test_mcp_product_' + owned.owner, 'brand': 'test_brand', 'dosageForm': 'drops', 'unitName': '滴', 'defaultDose': 1}
    product_id = 'test_product_replay_' + owned.owner
    products = [web.rpc('tools/call', {'name': 'create_supplement_product', 'arguments': product_args}, mcp_token, request_id=product_id) for _ in range(2)]
    parsed_products = [json.loads(value['content'][0]['text']) for value in products]
    assert all(value.get('success') is True for value in parsed_products)
    assert parsed_products[0]['product']['id'] == parsed_products[1]['product']['id']
    assert owned.sql(f"SELECT count(*) FROM supplement_products WHERE family_id='{family_id}'") == '1'
    passed('supplement product retries replay one PostgreSQL receipt and one product')

    mixed = {'method': 'BATCH', 'path': '/api/v1/mcp/atomic-records', 'body': {'requests': [
        {'method': 'POST', 'path': f'/api/v1/babies/{baby_id}/records/feeding', 'body': {'feedingType': 'formula', 'amountMl': '20', 'occurredAt': '2026-10-20T02:00:00Z'}, 'headers': {'Idempotency-Key': 'test_mixed_feeding_' + owned.owner}},
        {'method': 'POST', 'path': f'/api/v1/babies/{baby_id}/records/supplement', 'body': {'supplementName': 'test_mcp_supplement', 'amount': '1滴', 'occurredAt': '2026-10-20T02:00:00Z'}, 'headers': {'Idempotency-Key': 'test_mixed_supplement_' + owned.owner}},
        {'method': 'PUT', 'path': f'/api/v1/babies/{baby_id}/food-plan', 'body': {'baseVersion': '0', 'planData': {'plans': [{'id': 'test_plan_' + owned.owner, 'name': 'test_mcp_plan'}]}}, 'headers': {'Idempotency-Key': 'test_mixed_plan_' + owned.owner}},
    ]}}
    mixed_first, _ = api.request('POST', '/api/v1/mcp/bridge', mixed, token=mcp_token)
    mixed_replayed, _ = api.request('POST', '/api/v1/mcp/bridge', mixed, token=mcp_token)
    assert len(mixed_first['data']['results']) == 3
    assert [value['result'] for value in mixed_first['data']['results']] == [value['result'] for value in mixed_replayed['data']['results']]
    assert owned.sql(f"SELECT count(*) FROM feeding_records WHERE baby_id='{baby_id}'") == '2'
    assert owned.sql(f"SELECT count(*) FROM supplement_records WHERE baby_id='{baby_id}'") == '1'
    passed('mixed care/supplement/food-plan transaction commits together and safely replays after CAS version changes')

    # Force a failure at the second INSERT, after the first has reached PostgreSQL.
    # A nontransactional sequence witnesses both INSERT attempts; no mock can
    # substitute for the domain rows/receipts/cursor rollback under inspection.
    state_sql = f"""SELECT json_build_array(
        (SELECT count(*) FROM feeding_records WHERE baby_id='{baby_id}'),
        (SELECT count(*) FROM idempotency_receipts WHERE actor_id='{account['data']['user']['id']}'),
        (SELECT count(*) FROM family_changes WHERE family_id='{family_id}'),
        (SELECT cursor FROM family_sync_states WHERE family_id='{family_id}'),
        (SELECT count(*) FROM timeline_entries WHERE baby_id='{baby_id}')
    )::text"""
    before = owned.sql(state_sql)
    owned.sql("""CREATE SEQUENCE test_mcp_batch_witness;
        CREATE FUNCTION test_mcp_fail_second() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM nextval('test_mcp_batch_witness');
            IF NEW.notes='test_force_rollback' THEN
                RAISE EXCEPTION 'test deliberate second-item failure' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER test_mcp_batch_failure BEFORE INSERT ON feeding_records
        FOR EACH ROW EXECUTE FUNCTION test_mcp_fail_second();""")
    batch = {'method': 'BATCH', 'path': '/api/v1/mcp/atomic-records', 'body': {'requests': [
        {'method': 'POST', 'path': f'/api/v1/babies/{baby_id}/records/feeding', 'body': {'feedingType': 'formula', 'amountMl': '30', 'occurredAt': '2026-10-20T02:00:00Z'}, 'headers': {'Idempotency-Key': 'test_batch_ok_' + owned.owner}},
        {'method': 'POST', 'path': f'/api/v1/babies/{baby_id}/records/feeding', 'body': {'feedingType': 'formula', 'amountMl': '30', 'occurredAt': '2026-10-20T02:00:00Z', 'notes': 'test_force_rollback'}, 'headers': {'Idempotency-Key': 'test_batch_fail_' + owned.owner}},
    ]}}
    try:
        api.request('POST', '/api/v1/mcp/bridge', batch, token=mcp_token, status=400)
        assert owned.sql('SELECT last_value FROM test_mcp_batch_witness') == '2'
        assert owned.sql(state_sql) == before
    finally:
        owned.sql('DROP TRIGGER test_mcp_batch_failure ON feeding_records; DROP FUNCTION test_mcp_fail_second(); DROP SEQUENCE test_mcp_batch_witness;')
    passed('real PostgreSQL second-INSERT failure rolls back both domain rows and receipts/change/cursor/timeline')

    # Two deleted rows expose an unsafe "restore latest" retry: a missing
    # receipt would restore a different snapshot on the second request.
    record_ids = owned.sql(f"SELECT id FROM feeding_records WHERE baby_id='{baby_id}' AND deleted_at IS NULL ORDER BY id").splitlines()
    assert len(record_ids) == 2
    for index, record_id in enumerate(record_ids):
        api.request('POST', '/api/v1/mcp/bridge', {'method': 'DELETE', 'path': f'/api/v1/babies/{baby_id}/record-snapshots/feeding/{record_id}', 'body': {}, 'headers': {'Idempotency-Key': f'test_delete_{index}_' + owned.owner}}, token=mcp_token)
    restore = {'method': 'POST', 'path': f'/api/v1/babies/{baby_id}/record-snapshots/restore', 'body': {'entityType': 'feeding'}, 'headers': {'Idempotency-Key': 'test_restore_latest_' + owned.owner}}
    restored_first, _ = api.request('POST', '/api/v1/mcp/bridge', restore, token=mcp_token)
    restored_retry, _ = api.request('POST', '/api/v1/mcp/bridge', restore, token=mcp_token)
    assert restored_first == restored_retry
    assert owned.sql(f"SELECT count(*) FROM feeding_records WHERE baby_id='{baby_id}' AND deleted_at IS NULL") == '1'
    assert owned.sql(f"SELECT count(*) FROM record_snapshots WHERE baby_id='{baby_id}' AND restored") == '1'
    passed('restore-latest retry durably replays the same snapshot without restoring the next deleted row')

    web.request('POST', '/oauth/token', {'grant_type': 'refresh_token', 'client_id': client_id, 'refresh_token': issued['refresh_token'], 'scope': 'baby:read baby:write app:write', 'resource': auth['resource']}, status=400)
    refreshed, _ = web.request('POST', '/oauth/token', {'grant_type': 'refresh_token', 'client_id': client_id, 'refresh_token': issued['refresh_token'], 'scope': 'baby:read', 'resource': auth['resource']})
    assert set(refreshed['scope'].split()) == {'baby:read'}
    denied_write, _ = web.request('POST', '/mcp', {'jsonrpc': '2.0', 'id': 21, 'method': 'tools/call', 'params': {'name': 'record_feeding', 'arguments': {'type': 'formula', 'amountMl': 10}}}, token=refreshed['access_token'])
    assert denied_write.get('error', {}).get('code') in {-32600, -32602, -32003} or denied_write.get('result', {}).get('isError') is True
    passed('refresh cannot expand scope and narrowed read-only credentials cannot write')

    web.request('POST', '/oauth/revoke', {'client_id': client_id, 'token': refreshed['refresh_token']})
    web.request('POST', '/mcp', {'jsonrpc': '2.0', 'id': 22, 'method': 'tools/list'}, token=refreshed['access_token'], status=401)
    web.request('POST', '/oauth/token', {'grant_type': 'refresh_token', 'client_id': client_id, 'refresh_token': refreshed['refresh_token']}, status=400)
    passed('grant revocation immediately denies both access and refresh credentials')

    def issue_new_grant():
        authorized, _ = api.request('POST', '/api/v1/mcp/oauth/authorize', auth, token=app_token)
        tokens, _ = web.request('POST', '/oauth/token', {**token_request, 'code': authorized['data']['code']})
        return tokens

    for token_kind, hint in [('access_token', 'refresh_token'), ('refresh_token', 'access_token'), ('access_token', 'unknown_hint')]:
        tokens = issue_new_grant()
        web.request('POST', '/oauth/revoke', {'client_id': client_id, 'token': tokens[token_kind], 'token_type_hint': hint})
        web.request('POST', '/mcp', {'jsonrpc': '2.0', 'id': 23, 'method': 'tools/list'}, token=tokens['access_token'], status=401)
    passed('revocation ignores wrong or unknown token-type hints and revokes the real grant')

    tokens = issue_new_grant()
    user_id = account['data']['user']['id']
    baseline = owned.sql(state_sql)
    lock_process = subprocess.Popen(['docker', 'exec', '-i', '-e', 'PGPASSWORD=' + owned.password, owned.pg, 'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1', '-U', owned.role, '-d', owned.database], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=owned.env)
    try:
        lock_process.stdin.write(f"BEGIN; SET LOCAL statement_timeout='20s'; SELECT user_id FROM user_sync_states WHERE user_id='{user_id}' FOR UPDATE;\n")
        lock_process.stdin.flush()
        assert lock_process.stdout.readline().strip() == user_id

        def wait_for_user_lock_waiters(expected):
            for _ in range(100):
                waiting = int(owned.sql("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type='Lock' AND query LIKE '%user_sync_states%FOR UPDATE%'"))
                if waiting >= expected:
                    return
                time.sleep(.05)
            raise AssertionError(f'Expected {expected} real PostgreSQL user-lock waiters')

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            deletion = executor.submit(api.request, 'DELETE', '/api/v1/me', token=app_token)
            wait_for_user_lock_waiters(1)
            mutation = {'method': 'POST', 'path': f'/api/v1/babies/{baby_id}/records/feeding', 'body': {'feedingType': 'formula', 'amountMl': '10', 'occurredAt': '2026-10-20T03:00:00Z'}, 'headers': {'Idempotency-Key': 'test_delete_race_' + owned.owner}}
            writing = executor.submit(api.request, 'POST', '/api/v1/mcp/bridge', mutation, token=tokens['access_token'], status=401)
            wait_for_user_lock_waiters(2)
            lock_process.stdin.write('COMMIT;\n\\q\n')
            lock_process.stdin.flush()
            assert lock_process.wait(timeout=10) == 0
            deletion.result(timeout=15)
            writing.result(timeout=15)
        assert owned.sql(state_sql) == baseline
    finally:
        if lock_process.poll() is None:
            lock_process.kill()
        lock_process.communicate(timeout=5)
    passed('real PG barrier serializes account deletion before queued MCP write; revoked writer commits no side effects')


def main():
    if not __debug__:
        raise RuntimeError('Assertions must remain enabled')
    parser = argparse.ArgumentParser()
    parser.add_argument('--binary', type=Path, required=True)
    parser.add_argument('--standalone', type=Path)
    parser.add_argument('--legacy-public-client', action='store_true')
    parser.add_argument('--usage-dashboard', action='store_true')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if args.usage_dashboard and not args.report.resolve().is_relative_to(Path("/tmp")):
        parser.error("--usage-dashboard requires --report under /tmp for owned browser artifacts")
    if args.report.exists():
        raise RuntimeError('Refusing to overwrite an existing report')
    # Refuse to probe or reuse an already-running Web process.
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((WEB_HOST, 3089))
    owned = OWNED.OwnedEnvironment()
    directory = Path(tempfile.mkdtemp(prefix='growdesk-mcp-web-owned-', dir='/tmp'))
    web_process = None
    log = (directory / 'web-runtime.log').open('w+')
    report = {'status': 'FAIL', 'scope': 'owned Go + PostgreSQL/Redis + isolated Next HTTP MCP/OAuth', 'cases': []}
    try:
        owned.start()
        owned.env['PUBLIC_BASE_URL'] = WEB_BASE
        api_base = owned.serve(args.binary)
        stage_web(directory)
        env_values = {'NODE_ENV': 'development', 'DATABASE_URL': 'file:./dev_test.db', 'PORT': '3089', 'JWT_SECRET': 'test_web_only_' + secrets.token_hex(32), 'GROWDESK_ENABLED': 'true', 'GROWDESK_BACKEND': 'go', 'GROWDESK_API_URL': api_base, 'GROWDESK_GO_API_URL': api_base, 'GROWDESK_WEB_ORIGIN': WEB_BASE, 'NEXT_PUBLIC_APP_URL': WEB_BASE, 'BABY_PANEL_URL': WEB_BASE, 'APP_URL': WEB_BASE, 'AI_API_KEY': 'test_fake_key', 'OPENAI_API_KEY': 'test_fake_key', 'AI_BASE_URL': 'http://127.0.0.1:1/v1', 'AI_MODEL': 'test_no_provider', 'NEXT_TELEMETRY_DISABLED': '1'}
        (directory / '.env.test').write_text(''.join(f'{key}={value}\n' for key, value in env_values.items()))
        (directory / '.env.test').chmod(0o600)
        runtime_env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'LANG': 'C.UTF-8', 'TZ': 'UTC', 'NODE_TEST_CONTEXT': 'owned_mcp_integration', **env_values}
        unit_env = {key: value for key, value in runtime_env.items() if key != 'NODE_TEST_CONTEXT'}
        subprocess.run(['node', '--import', 'tsx', '--test', '--test-concurrency=1', 'tests/unit/mcp-client.test.ts', 'tests/unit/oauth-redirect-uri.test.ts', 'tests/unit/mcp-health-measurement-actions.test.ts'], cwd=directory, env=unit_env, check=True)
        if args.standalone:
            standalone = args.standalone.resolve()
            if not str(standalone).startswith('/tmp/') or not (standalone / 'server.js').is_file():
                raise RuntimeError('Standalone candidate must be an explicit /tmp artifact with server.js')
            web_process = subprocess.Popen(['node', str(standalone / 'server.js')], cwd=standalone, env={**runtime_env, 'NODE_ENV': 'production', 'HOSTNAME': WEB_HOST}, stdout=log, stderr=log, start_new_session=True)
        else:
            web_process = subprocess.Popen(['node', str(WEB / 'node_modules/next/dist/bin/next'), 'dev', '--webpack', '--hostname', WEB_HOST, '--port', '3089'], cwd=directory, env=runtime_env, stdout=log, stderr=log, start_new_session=True)
        web = Client(WEB_BASE)
        for _ in range(180):
            if web_process.poll() is not None:
                raise RuntimeError('Owned Web process exited; see private runtime log')
            try:
                web.request('GET', '/.well-known/oauth-authorization-server')
                break
            except (OSError, AssertionError):
                time.sleep(.5)
        else:
            raise RuntimeError('Owned Web listener failed to become ready')
        args.report.parent.mkdir(parents=True, exist_ok=True)
        run_cases(Client(api_base), web, owned, report['cases'], legacy_public_client=args.legacy_public_client, usage_dashboard=args.usage_dashboard, report_directory=args.report.parent)
        assert not (directory / 'dev_test.db').exists(), 'Shared MCP must never initialize SQLite'
        report['status'] = 'PASS'
        print(f'PASS {len(report["cases"])} real MCP/OAuth cross-runtime scenarios', flush=True)
    finally:
        if web_process is not None and web_process.poll() is None:
            os.killpg(web_process.pid, signal.SIGTERM)
            try:
                web_process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(web_process.pid, signal.SIGKILL)
                web_process.wait(timeout=5)
        owned.close()
        log.close()
        report['runtimeLog'] = str(directory / 'web-runtime.log')
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        # The source/log directory is retained for failure diagnosis; credentials
        # and every owned service have been removed.
        (directory / '.env.test').unlink(missing_ok=True)


if __name__ == '__main__':
    main()
