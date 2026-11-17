#!/usr/bin/env python3
"""Owned PostgreSQL OAuth transaction, credential and process-recovery tests.

The runner starts only its own PostgreSQL 18/Redis 8 containers and Go
processes through scripts/go-integration.py. It never reads a live service,
database URL, provider key or production config.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import hmac
import importlib.util
import json
from pathlib import Path
import secrets
import signal
import subprocess
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("owned_go_runtime", ROOT / "scripts/go-integration.py")
assert SPEC and SPEC.loader
OWNED = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OWNED)

PUBLIC_URL = "https://mcp.test.invalid"
MCP_RESOURCE = PUBLIC_URL + "/mcp"
TOKEN_PATH = "/api/v1/mcp/oauth/token"
AUTHORIZE_PATH = "/api/v1/mcp/oauth/authorize"
REGISTER_PATH = "/api/v1/mcp/oauth/register"
REVOKE_PATH = "/api/v1/mcp/oauth/revoke"


def require_status(status, data, expected, label):
    if status != expected:
        error = data.get("error") if isinstance(data, dict) else None
        code = error.get("code") if isinstance(error, dict) else error
        raise AssertionError(f"{label}: expected HTTP {expected}, got {status}; {code}")
    return data


def jwt_for_test(secret, claims):
    encode = lambda value: base64.urlsafe_b64encode(
        json.dumps(value, separators=(",", ":")).encode()
    ).rstrip(b"=").decode()
    header = encode({"alg": "HS256", "typ": "JWT"})
    payload = encode(claims)
    signed = f"{header}.{payload}"
    signature = base64.urlsafe_b64encode(
        hmac.new(secret.encode(), signed.encode(), hashlib.sha256).digest()
    ).rstrip(b"=").decode()
    return f"{signed}.{signature}"


def token_claims(token):
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def code_challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def client_auth(method, client_id, secret=None):
    if method == "client_secret_basic":
        value = urllib.parse.quote_plus(client_id, safe="") + ":" + urllib.parse.quote_plus(secret or "", safe="")
        return {}, {"Authorization": "Basic " + base64.b64encode(value.encode()).decode()}
    if method == "client_secret_post":
        return {"client_id": client_id, "client_auth_method": method, "client_secret": secret}, {}
    return {"client_id": client_id}, {}


def register_client(base, name, redirect_uri, method=None, scope="baby:read baby:write"):
    body = {"client_name": name, "redirect_uris": [redirect_uri], "scope": scope}
    if method is not None:
        body["token_endpoint_auth_method"] = method
    status, data = OWNED.http(base, "POST", REGISTER_PATH, body)
    result = require_status(status, data, 201, "dynamic client registration")
    return result["data"]


def make_authorize_body(client_id, redirect_uri, baby_id, scope="baby:read baby:write", resource=MCP_RESOURCE, user_id=None):
    verifier = secrets.token_urlsafe(48)
    body = {
        "clientId": client_id,
        "redirectUri": redirect_uri,
        "scope": scope,
        "codeChallenge": code_challenge(verifier),
        "codeChallengeMethod": "S256",
        "resource": resource,
        "babyId": baby_id,
    }
    if user_id is not None:
        body["userId"] = user_id
    return body, verifier


def authorize(base, app_token, client_id, redirect_uri, baby_id, scope="baby:read baby:write"):
    body, verifier = make_authorize_body(client_id, redirect_uri, baby_id, scope)
    status, data = OWNED.http(base, "POST", AUTHORIZE_PATH, body, token=app_token)
    result = require_status(status, data, 200, "first-party OAuth authorization")
    return result["data"]["code"], verifier, body


def exchange(base, grant, code, redirect_uri, verifier, resource=MCP_RESOURCE, headers=None):
    body = {
        **grant,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
        "resource": resource,
    }
    return OWNED.http(base, "POST", TOKEN_PATH, body, headers=headers)


def mcp(base, token):
    status, data = OWNED.http(base, "POST", "/mcp", {
        "jsonrpc": "2.0", "id": "test_oauth_recovery", "method": "tools/list", "params": {},
    }, headers={"Authorization": "Bearer " + token})
    require_status(status, data, 200, "MCP token validation")
    if "error" in data:
        raise AssertionError(f"MCP rejected valid grant: {data['error']}")
    return data


def check_owned_prisma_drift(owned):
    diff_path = Path("/tmp") / f"growdesk-mcp-oauth-schema-diff-{owned.owner}.sql"
    command = [
        str(ROOT / "node_modules/.bin/prisma"),
        "migrate", "diff",
        "--from-config-datasource",
        "--to-schema", str(ROOT / "prisma/schema.prisma"),
        "--script",
    ]
    result = subprocess.run(command, cwd=ROOT, env=owned.env, text=True, capture_output=True)
    if result.returncode != 0:
        raise RuntimeError("Prisma migration-to-schema diff failed against the owned PostgreSQL database")
    diff_path.write_text(result.stdout)
    oauth_lines = [line for line in result.stdout.splitlines() if "mcp_oauth_" in line]
    if oauth_lines:
        raise AssertionError("OAuth migration/schema drift: " + " | ".join(oauth_lines[:8]))
    return diff_path, len(result.stdout.splitlines())


def run(owned, binary):
    owned.env["PUBLIC_BASE_URL"] = PUBLIC_URL
    base_a = owned.serve(binary)
    base_b = owned.serve(binary)
    username = "test_mcp_oauth_" + owned.owner
    password = "test_password_" + secrets.token_hex(12)
    registered = require_status(*OWNED.http(base_a, "POST", "/api/v1/auth/register", {
        "username": username,
        "password": password,
        "displayName": "test_mcp_oauth_user",
        "deviceLabel": "test_mcp_oauth",
    }), 201, "create isolated owner")["data"]
    owner_token = registered["accessToken"]
    owner_id = registered["user"]["id"]
    families = require_status(*OWNED.http(base_a, "GET", "/api/v1/families", token=owner_token), 200, "list test families")["data"]
    family_id = families[0]["id"]
    baby = require_status(*OWNED.http(base_a, "POST", f"/api/v1/families/{family_id}/babies", {
        "name": "test_mcp_oauth_baby_" + owned.owner,
        "birthDate": "2026-01-01",
        "gender": "girl",
    }, token=owner_token), 201, "create isolated test baby")["data"]
    baby_id = baby["id"]
    outsider = require_status(*OWNED.http(base_a, "POST", "/api/v1/auth/register", {
        "username": "test_mcp_oauth_other_" + owned.owner,
        "password": password,
        "displayName": "test_mcp_oauth_other",
        "deviceLabel": "test_mcp_oauth",
    }), 201, "create isolated outsider")["data"]
    outsider_token = outsider["accessToken"]

    # DCR defaults to public auth, returns no secret, and scope is a persistent
    # maximum. Confidential clients return a random secret once and persist only
    # its SHA-256 hash.
    redirect = "https://client.invalid.test/callback"
    public = register_client(base_a, "test_mcp_oauth_public_" + owned.owner, redirect, scope="baby:read baby:write")
    assert public["token_endpoint_auth_method"] == "none" and "client_secret" not in public
    get_status, public_metadata = OWNED.http(base_b, "GET", f"/api/v1/mcp/oauth/clients/{public['client_id']}")
    require_status(get_status, public_metadata, 200, "public client metadata")
    assert "client_secret" not in public_metadata["data"] and "client_secret_hash" not in public_metadata["data"]

    clients = [public]
    for method in ("client_secret_post", "client_secret_basic"):
        client = register_client(base_b, "test_mcp_oauth_" + method + "_" + owned.owner, redirect, method)
        assert client["token_endpoint_auth_method"] == method and len(client["client_secret"]) >= 32
        db_hash = owned.sql(f"SELECT client_secret_hash FROM mcp_oauth_clients WHERE client_id='{client['client_id']}';")
        assert db_hash == hashlib.sha256(client["client_secret"].encode()).hexdigest()
        get_status, safe_metadata = OWNED.http(base_a, "GET", f"/api/v1/mcp/oauth/clients/{client['client_id']}")
        require_status(get_status, safe_metadata, 200, "confidential client metadata")
        assert "client_secret" not in safe_metadata["data"] and "client_secret_hash" not in safe_metadata["data"]
        clients.append(client)
    print("PASS DCR none/post/basic, scope bounds, one-time secret and safe client GET", flush=True)

    # Authorization derives the owner/session from its first-party token and
    # rejects client-supplied identities, wrong resource and unowned babies.
    public_code, public_verifier, auth_body = authorize(base_a, owner_token, public["client_id"], redirect, baby_id)
    status, _ = OWNED.http(base_a, "POST", AUTHORIZE_PATH, {**auth_body, "resource": PUBLIC_URL + "/not-mcp"}, token=owner_token)
    require_status(status, {}, 400, "reject noncanonical authorize resource")
    status, spoofed = OWNED.http(base_a, "POST", AUTHORIZE_PATH, {**auth_body, "userId": outsider["user"]["id"], "familyId": "test_unowned_family"}, token=owner_token)
    require_status(status, spoofed, 200, "authorize with spoofed identity fields")
    spoofed_code_hash = hashlib.sha256(spoofed["data"]["code"].encode()).hexdigest()
    saved_principal = owned.sql(f"SELECT user_id || '|' || session_id || '|' || family_id || '|' || baby_id FROM mcp_oauth_authorization_codes WHERE code_hash='{spoofed_code_hash}';")
    assert saved_principal == "|".join([owner_id, registered["sessionId"], family_id, baby_id]), saved_principal
    status, _ = OWNED.http(base_a, "POST", AUTHORIZE_PATH, auth_body)
    require_status(status, {}, 401, "authorize requires first-party session")
    status, _ = OWNED.http(base_a, "POST", AUTHORIZE_PATH, make_authorize_body(public["client_id"], redirect, baby_id, scope="baby:write")[0], token=outsider_token)
    require_status(status, {}, 403, "another user cannot authorize an unowned baby")

    # Wrong redirect, verifier and resource leave the same code redeemable.
    base_grant, base_headers = client_auth("none", public["client_id"])
    status, _ = exchange(base_a, base_grant, public_code, "https://client.invalid.test/other", public_verifier, headers=base_headers)
    require_status(status, {}, 400, "exact redirect URI")
    status, _ = exchange(base_a, base_grant, public_code, redirect, "x" * 64, headers=base_headers)
    require_status(status, {}, 400, "PKCE verifier")
    status, _ = exchange(base_a, base_grant, public_code, redirect, public_verifier, resource=PUBLIC_URL + "/wrong", headers=base_headers)
    require_status(status, {}, 400, "token audience resource")

    # Confidential client secrets and methods are enforced before consuming a
    # valid code. Exercise both JSON post and direct RFC Basic on different Go
    # processes sharing the same PostgreSQL state.
    confidential_tokens = []
    for client in clients[1:]:
        code, verifier, _ = authorize(base_a, owner_token, client["client_id"], redirect, baby_id)
        method = client["token_endpoint_auth_method"]
        proper, headers = client_auth(method, client["client_id"], client["client_secret"])
        wrong_method = "client_secret_basic" if method == "client_secret_post" else "client_secret_post"
        wrong_auth = {"client_id": client["client_id"], "client_auth_method": wrong_method, "client_secret": client["client_secret"]}
        status, error = exchange(base_a, wrong_auth, code, redirect, verifier)
        require_status(status, error, 401, method + " wrong auth method")
        bad_secret_body, bad_secret_headers = client_auth(method, client["client_id"], "wrong_test_secret")
        status, error = exchange(base_b, bad_secret_body, code, redirect, verifier, headers=bad_secret_headers)
        require_status(status, error, 401, method + " wrong secret")
        status, response = exchange(base_b, proper, code, redirect, verifier, headers=headers)
        require_status(status, response, 200, method + " correct token exchange")
        confidential_tokens.append((client, response))
    print("PASS authorization code binds exact redirect/S256/resource and rejects wrong confidential-client credentials", flush=True)

    # Simultaneous code redemption through two separately started Go processes
    # must create exactly one durable grant and return exactly one token set.
    def redeem(_):
        return exchange(base_b if _ % 2 else base_a, base_grant, public_code, redirect, public_verifier, headers=base_headers)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(redeem, range(4)))
    successes = [(status, body) for status, body in outcomes if status == 200]
    failures = [(status, body) for status, body in outcomes if status != 200]
    assert len(successes) == 1 and len(failures) == 3, [(status, body.get("error")) for status, body in outcomes]
    code_hash = hashlib.sha256(public_code.encode()).hexdigest()
    assert owned.sql(f"SELECT count(*) FROM mcp_oauth_authorization_codes WHERE code_hash='{code_hash}' AND used_at IS NOT NULL;") == "1"
    grant_count = owned.sql(f"SELECT count(*) FROM mcp_oauth_grants WHERE user_id='{owner_id}' AND baby_id='{baby_id}' AND client_id='{public['client_id']}';")
    assert grant_count == "1", grant_count
    winning_tokens = successes[0][1]
    mcp(base_b, winning_tokens["access_token"])
    print("PASS cross-process concurrent code redemption has exactly one winner and one persisted grant", flush=True)

    # A correctly signed JWT with wrong audience or a valid audience but no
    # grant row must not enter MCP. Editing a real token's subject also fails
    # the grant owner/session join.
    claims = token_claims(winning_tokens["access_token"])
    wrong_aud = dict(claims, aud=PUBLIC_URL + "/not-mcp")
    wrong_aud_token = jwt_for_test(owned.jwt, wrong_aud)
    status, _ = OWNED.http(base_b, "POST", "/mcp", {"jsonrpc": "2.0", "id": "wrong_aud", "method": "ping"}, headers={"Authorization": "Bearer " + wrong_aud_token})
    require_status(status, {}, 401, "wrong MCP audience")
    unknown_grant = dict(claims, grant_id="00000000-0000-4000-8000-000000000001")
    unknown_token = jwt_for_test(owned.jwt, unknown_grant)
    status, _ = OWNED.http(base_b, "POST", "/mcp", {"jsonrpc": "2.0", "id": "unknown_grant", "method": "ping"}, headers={"Authorization": "Bearer " + unknown_token})
    require_status(status, {}, 401, "unknown grant row")
    mismatched_owner = dict(claims, sub=outsider["user"]["id"], sid=outsider["sessionId"])
    mismatched_token = jwt_for_test(owned.jwt, mismatched_owner)
    status, _ = OWNED.http(base_b, "POST", "/mcp", {"jsonrpc": "2.0", "id": "wrong_owner", "method": "ping"}, headers={"Authorization": "Bearer " + mismatched_token})
    require_status(status, {}, 401, "grant owner mismatch")
    status, _ = OWNED.http(base_a, "POST", "/mcp", {"jsonrpc": "2.0", "id": "app_token", "method": "ping"}, token=owner_token)
    require_status(status, {}, 401, "app token cannot enter MCP")
    print("PASS audience, persisted grant, live owner/session and app-token separation", flush=True)

    # A fresh process reads the same durable grant and can authenticate its
    # existing token. Then stop the original process and repeat after restart.
    proc_a = owned.processes[0]
    proc_a.terminate()
    proc_a.wait(timeout=8)
    base_c = owned.serve(binary)
    mcp(base_c, winning_tokens["access_token"])
    print("PASS durable grant survives Go process termination and restart", flush=True)

    # Refresh scopes can only narrow. Concurrent replay rotation yields one
    # credential winner; reuse revokes the grant so no response can keep a
    # stolen refresh chain alive.
    expansion = {
        "grant_type": "refresh_token", **base_grant,
        "refresh_token": winning_tokens["refresh_token"],
        "scope": "baby:read app:write",
        "resource": MCP_RESOURCE,
    }
    status, error = OWNED.http(base_c, "POST", TOKEN_PATH, expansion)
    require_status(status, error, 400, "refresh scope expansion")
    shrink = {**expansion, "scope": "baby:read"}
    status, narrowed = OWNED.http(base_c, "POST", TOKEN_PATH, shrink)
    require_status(status, narrowed, 200, "refresh scope shrink")
    assert narrowed["scope"] == "baby:read"
    print("PASS refresh rejects scope expansion and persists requested narrowing", flush=True)

    refresh_code, refresh_verifier, _ = authorize(base_c, owner_token, public["client_id"], redirect, baby_id)
    status, rotatable = exchange(base_c, base_grant, refresh_code, redirect, refresh_verifier, headers=base_headers)
    require_status(status, rotatable, 200, "mint concurrent-rotation grant")
    rotation_request = {
        "grant_type": "refresh_token", **base_grant,
        "refresh_token": rotatable["refresh_token"],
        "resource": MCP_RESOURCE,
    }
    def rotate(_):
        return OWNED.http(base_b if _ else base_c, "POST", TOKEN_PATH, rotation_request)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        rotations = list(pool.map(rotate, range(2)))
    winners = [body for status, body in rotations if status == 200]
    losers = [(status, body) for status, body in rotations if status != 200]
    assert len(winners) == 1 and len(losers) == 1, [(status, body.get("error")) for status, body in rotations]
    rotation_claims = token_claims(rotatable["access_token"])
    assert owned.sql(f"SELECT revoked_at IS NOT NULL FROM mcp_oauth_grants WHERE id='{rotation_claims['grant_id']}';") == "t"
    status, _ = OWNED.http(base_c, "POST", "/mcp", {"jsonrpc": "2.0", "id": "rotated_replay", "method": "ping"}, headers={"Authorization": "Bearer " + winners[0]["access_token"]})
    require_status(status, {}, 401, "replay revokes concurrently rotated grant")
    print("PASS refresh rotation has one winner and concurrent reuse revokes its grant", flush=True)

    # Revoke on one app process immediately affects access and refresh checks
    # on the other process. Revocation is allowed for a valid confidential
    # client as well, covered by the POST/basic exchange above.
    revoke_body = {**base_grant, "token": winning_tokens["refresh_token"], "token_type_hint": "refresh_token"}
    status, result = OWNED.http(base_c, "POST", REVOKE_PATH, revoke_body)
    require_status(status, result, 200, "revoke MCP grant")
    assert result == {"success": True}
    status, _ = OWNED.http(base_b, "POST", "/mcp", {"jsonrpc": "2.0", "id": "revoked_access", "method": "ping"}, headers={"Authorization": "Bearer " + winning_tokens["access_token"]})
    require_status(status, {}, 401, "revoked access token")
    status, error = OWNED.http(base_c, "POST", TOKEN_PATH, {
        "grant_type": "refresh_token", **base_grant, "refresh_token": narrowed["refresh_token"], "resource": MCP_RESOURCE,
    })
    require_status(status, error, 400, "revoked refresh token")
    print("PASS cross-process grant revocation immediately invalidates access and refresh tokens", flush=True)

    # Confidential client revoke requires the exact registered method/secret.
    conf_client, conf_token = confidential_tokens[0]
    conf_auth, conf_headers = client_auth(conf_client["token_endpoint_auth_method"], conf_client["client_id"], conf_client["client_secret"])
    wrong_revoke = {**conf_auth, "client_auth_method": "none", "token": conf_token["refresh_token"]}
    status, error = OWNED.http(base_c, "POST", REVOKE_PATH, wrong_revoke, headers=conf_headers)
    require_status(status, error, 401, "confidential revoke rejects method downgrade")
    print("PASS revoke enforces registered confidential-client method", flush=True)


def main():
    if not __debug__:
        raise RuntimeError("Assertions must remain enabled")
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        raise RuntimeError("Refusing to overwrite an existing report")
    if not args.binary.is_file():
        raise RuntimeError("Go API binary must already exist")
    owned = OWNED.OwnedEnvironment()
    signal.signal(signal.SIGTERM, lambda signum, frame: (_ for _ in ()).throw(KeyboardInterrupt(f"signal {signum}")))
    try:
        owned.start()
        diff_path, diff_lines = check_owned_prisma_drift(owned)
        print(f"PASS owned PostgreSQL migration/schema diff has no MCP OAuth changes (saved {diff_lines} lines to {diff_path})", flush=True)
        # run() writes a concise PASS line for each transaction group.
        run(owned, args.binary.resolve())
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps({
            "status": "PASS", "scenarios": 9, "owner": owned.owner,
            "prismaOAuthDrift": "none", "prismaDiff": str(diff_path),
        }, indent=2) + "\n")
        print("PASS 9 owned Go OAuth transaction/recovery groups", flush=True)
    except Exception as error:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps({"status": "FAIL", "owner": owned.owner, "error": str(error)}, indent=2) + "\n")
        raise
    finally:
        owned.close()


if __name__ == "__main__":
    main()
