#!/usr/bin/env python3
"""Stage an MCP-only candidate from the 2026-10-06 test-backend baseline.

The script reads the named baseline plus an explicit allowlist of MCP donor
files from the current workspace. It writes only /tmp/growdesk-mcp-candidate-20261020.
It intentionally excludes env files, dependency trees, evidence, and scratch data.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path


BASELINE = Path("/home/ubuntu/growdesk/web-nutrition-releases/20261006/test-backend")
DONOR = Path("/home/ubuntu/Github/growdesk-server")
OUT = Path("/tmp/growdesk-mcp-candidate-20261020")
NODE_MODULES = Path("/home/ubuntu/Github/growdesk-server/node_modules")

EXCLUDED_DIRS = {
    ".git", ".review", "node_modules", ".next", ".turbo", "coverage",
    "evidence", "scratch", "dist",
}
EXCLUDED_FILE_PARTS = ("secret", "credential", "private-key")
EXCLUDED_SUFFIXES = {".pem", ".key", ".p12", ".pfx"}


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def safe_source_name(name: str) -> bool:
    lower = name.lower()
    if lower == ".env" or lower.startswith(".env."):
        return False
    if any(part in lower for part in EXCLUDED_FILE_PARTS):
        return False
    if Path(name).suffix.lower() in EXCLUDED_SUFFIXES:
        return False
    return True


def copy_baseline() -> dict[str, str]:
    if not BASELINE.is_dir():
        raise SystemExit(f"baseline not found: {BASELINE}")
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    copied: dict[str, str] = {}
    for root, dirs, files in os.walk(BASELINE, followlinks=False):
        root_path = Path(root)
        dirs[:] = [
            name for name in dirs
            if name not in EXCLUDED_DIRS and safe_source_name(name)
            and not (root_path / name).is_symlink()
        ]
        relative_root = root_path.relative_to(BASELINE)
        for name in files:
            if not safe_source_name(name):
                continue
            source = root_path / name
            if source.is_symlink():
                continue
            relative = relative_root / name
            target = OUT / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            copied[relative.as_posix()] = digest(source)
    return copied


def read_text(root: Path, relative: str) -> str:
    return (root / relative).read_text(encoding="utf-8")


def write_text(root: Path, relative: str, content: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def replace_once(content: str, old: str, new: str, label: str) -> str:
    count = content.count(old)
    if count != 1:
        raise RuntimeError(f"expected one {label} anchor, found {count}")
    return content.replace(old, new, 1)


def function_block(content: str, start: str, next_start: str | None) -> str:
    first = content.find(start)
    if first < 0:
        raise RuntimeError(f"missing function anchor: {start}")
    if next_start is None:
        return content[first:]
    last = content.find(next_start, first + len(start))
    if last < 0:
        raise RuntimeError(f"missing following function anchor: {next_start}")
    return content[first:last]


def graft_file(relative: str, grafts: dict[str, dict[str, str]]) -> None:
    source = DONOR / relative
    if not source.is_file():
        raise RuntimeError(f"donor file missing: {source}")
    target = OUT / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    grafts[relative] = {"source_sha256": digest(source), "candidate_sha256": digest(target)}


def patch_contract_sources() -> None:
    routes_path = "packages/contracts/src/routes.ts"
    routes = read_text(OUT, routes_path)
    old_imports = '''import {
  OAuthServerMetadataSchema,
  OAuthProtectedResourceMetadataSchema,
  OAuthTokenRequestSchema,
  OAuthTokenResponseSchema,
  OAuthRevokeTokenRequestSchema,
  OAuthRevokeTokenResponseSchema,
  McpRpcRequestSchema,
  McpRpcResponseSchema,
} from "./mcp.js";'''
    new_imports = '''import {
  OAuthProtectedResourceMetadataSchema,
  OAuthRevokeTokenResponseSchema,
  McpRpcRequestSchema,
  McpRpcResponseSchema,
} from "./mcp.js";
import {
  McpOAuthServerMetadataSchema,
  McpOAuthTokenRequestSchema,
  McpOAuthTokenResponseSchema,
  McpOAuthRevokeRequestSchema,
  McpOAuthProtocolErrorSchema,
} from "./mcp-oauth.js";'''
    routes = replace_once(routes, old_imports, new_imports, "legacy OAuth import block")
    routes = replace_once(
        routes,
        "responses: { 200: OAuthServerMetadataSchema },",
        "responses: { 200: McpOAuthServerMetadataSchema },",
        "MCP OAuth metadata schema",
    )
    routes = replace_once(routes, "body: OAuthTokenRequestSchema,", "body: McpOAuthTokenRequestSchema,", "MCP token request schema")
    routes = replace_once(
        routes,
        "responses: { 200: OAuthTokenResponseSchema, 400: ApiErrorRef, 401: ApiErrorRef },",
        "responses: { 200: McpOAuthTokenResponseSchema, 400: McpOAuthProtocolErrorSchema, 401: McpOAuthProtocolErrorSchema },",
        "MCP token response schema",
    )
    routes = replace_once(routes, "body: OAuthRevokeTokenRequestSchema,", "body: McpOAuthRevokeRequestSchema,", "MCP revoke request schema")
    write_text(OUT, routes_path, routes)

    all_routes_path = "packages/contracts/src/all-routes.ts"
    all_routes = read_text(OUT, all_routes_path)
    all_routes = replace_once(
        all_routes,
        'import { WEB_AI_ROUTE_DEFINITIONS } from "./web-ai.js";\n',
        'import { WEB_AI_ROUTE_DEFINITIONS } from "./web-ai.js";\n'
        'import { MCP_OAUTH_ROUTE_DEFINITIONS } from "./mcp-oauth.js";\n'
        'import { MCP_BRIDGE_ROUTE_DEFINITIONS } from "./mcp-bridge.js";\n',
        "MCP route definition imports",
    )
    all_routes = replace_once(
        all_routes,
        "  ...WEB_AI_ROUTE_DEFINITIONS,\n",
        "  ...WEB_AI_ROUTE_DEFINITIONS,\n"
        "  ...MCP_OAUTH_ROUTE_DEFINITIONS,\n"
        "  ...MCP_BRIDGE_ROUTE_DEFINITIONS,\n",
        "MCP route definition spread",
    )
    write_text(OUT, all_routes_path, all_routes)

    index_path = "packages/contracts/src/index.ts"
    index = read_text(OUT, index_path)
    index = replace_once(
        index,
        'export * from "./mcp.js";\n',
        'export * from "./mcp.js";\n'
        'export * from "./mcp-oauth.js";\n'
        'export * from "./mcp-bridge.js";\n',
        "MCP schema exports",
    )
    write_text(OUT, index_path, index)


def patch_backend() -> None:
    register_path = "internal/backend/register.go"
    register = read_text(OUT, register_path)
    register = replace_once(
        register,
        "\ts.registerMcpOAuth()\n\ts.registerPassport()",
        "\ts.registerMcpOAuth()\n\ts.registerMcpBridge()\n\ts.registerPassport()",
        "MCP bridge registration",
    )
    write_text(OUT, register_path, register)

    server_path = "internal/backend/server.go"
    server = read_text(OUT, server_path)
    server = replace_once(
        server,
        '"createGrowthMeasurement", "updateGrowthMeasurement", "createMedicalReport", "createVaccineRecord", "executeSyncCommands":',
        '"createGrowthMeasurement", "updateGrowthMeasurement", "createMedicalReport", "createVaccineRecord", "executeSyncCommands", "bridgeMcpDomainRequest":',
        "MCP raw body dispatch",
    )
    write_text(OUT, server_path, server)

    scope_path = "internal/backend/scope.go"
    baseline_scope = read_text(OUT, scope_path)
    donor_scope = read_text(DONOR, scope_path)
    old_lock = function_block(baseline_scope, "func lockFamily(", "func bumpPermission(")
    new_lock = function_block(donor_scope, "func lockFamily(", "func bumpPermission(")
    write_text(OUT, scope_path, baseline_scope.replace(old_lock, new_lock, 1))

    auth_path = "internal/backend/auth.go"
    auth = read_text(OUT, auth_path)
    start = auth.index("func (s *Server) deleteCurrentUser(")
    end = auth.find("\nfunc ", start + 1)
    if end < 0:
        raise RuntimeError("deleteCurrentUser function boundary not found")
    block = auth[start:end]
    block = replace_once(
        block,
        "\tdefer rollback(tx)\n",
        "\tdefer rollback(tx)\n"
        "\tif err = lockUser(ctx, tx, r.Principal.UserID); err != nil {\n"
        "\t\treturn Result{}, err\n"
        "\t}\n",
        "current user deletion user lock",
    )
    write_text(OUT, auth_path, auth[:start] + block + auth[end:])

    inventory_test_path = "internal/backend/foundation_test.go"
    inventory_test = read_text(OUT, inventory_test_path)
    inventory_test = replace_once(
        inventory_test,
        "if len(c.Routes) != 161 {",
        "if len(c.Routes) != 166 {",
        "MCP-expanded contract operation count",
    )
    write_text(OUT, inventory_test_path, inventory_test)

    # The domain handler keeps its normal REST semantics. This MCP-only Tx
    # helper reuses the same field conversion and insert operation.
    catalog_path = "internal/backend/supplement_catalog.go"
    catalog = read_text(OUT, catalog_path)
    donor_catalog = read_text(DONOR, catalog_path)
    helpers = function_block(
        donor_catalog,
        "func supplementProductValues(",
        "func (s *Server) mutateSupplementProduct(",
    )
    catalog = replace_once(
        catalog,
        "func (s *Server) mutateSupplementProduct(",
        helpers + "func (s *Server) mutateSupplementProduct(",
        "MCP supplement Tx helper insertion point",
    )
    write_text(OUT, catalog_path, catalog)

    food_path = "internal/backend/food_plan.go"
    base_food = read_text(OUT, food_path)
    donor_food = read_text(DONOR, food_path)
    start_marker = "func (s *Server) saveFoodPlan("
    base_start = base_food.find(start_marker)
    donor_start = donor_food.find(start_marker)
    if base_start < 0 or donor_start < 0:
        raise RuntimeError("food plan save function not found")
    if "\nfunc " in base_food[base_start + len(start_marker):]:
        raise RuntimeError("baseline saveFoodPlan is not the final function; refusing broad replacement")
    write_text(OUT, food_path, base_food[:base_start] + donor_food[donor_start:])


def patch_snapshot_restore() -> dict[str, str]:
    """Apply only the donor's durable receipt hunks to baseline restore logic."""
    relative = "internal/backend/record_snapshots.go"
    baseline = read_text(OUT, relative)
    donor = read_text(DONOR, relative)
    lookup = '''\t\tkey:=r.HTTP.Header.Get("Idempotency-Key")
\t\trequestHash,err:=snapshotHash(Object{"operation":"restore_snapshot","familyId":scope.FamilyID,"babyId":scope.BabyID,"snapshotId":id,"entityType":text(r.Body["entityType"])});if err!=nil{return Result{},err}
\t\tif key!=""{
\t\t\treceipt,lookupErr:=one(ctx,tx,`SELECT to_jsonb(i) FROM idempotency_receipts i WHERE actor_id=$1 AND scope_id=$2 AND command_id=$3`,r.Principal.UserID,scope.FamilyID,key)
\t\t\tif lookupErr==nil{
\t\t\t\tif strings.TrimSpace(text(receipt["request_hash"]))!=requestHash{return Result{},reusedKey(key)}
\t\t\t\tresponse:=obj(receipt["response_body"]);if response==nil{return Result{},apiError(500,"INVALID_RECEIPT","Stored restore receipt has no result")}
\t\t\t\treturn ok(response)
\t\t\t}
\t\t\tif !errors.Is(lookupErr,pgx.ErrNoRows){return Result{},lookupErr}
\t\t}
'''
    old_return = '''\t\treturn ok(Object{"success":true,"snapshotId":id,"restoredId":targetID,"entityType":kind,"version":strconv.FormatInt(version,10)})'''
    completion = '''\t\tresponse:=Object{"success":true,"snapshotId":id,"restoredId":targetID,"entityType":kind,"version":strconv.FormatInt(version,10)}
\t\tif key!=""{
\t\t\traw,err:=jsonText(response);if err!=nil{return Result{},err}
\t\t\tif _,err=tx.Exec(ctx,`INSERT INTO idempotency_receipts(actor_id,scope_id,command_id,request_hash,result_code,response_body,completed_at)
\t\t\t\tVALUES($1,$2,$3,$4,200,$5::jsonb,NOW())`,r.Principal.UserID,scope.FamilyID,key,requestHash,raw);err!=nil{return Result{},err}
\t\t}
\t\treturn ok(response)'''
    id_line = '''\t\tid:=r.Params["snapshotId"];if id==""{id=text(r.Body["snapshotId"])}
'''
    # The current donor must differ from the selected baseline by exactly the
    # receipt lookup-before-selection and same-transaction receipt write.
    normalized = replace_once(donor, lookup, "", "donor restore receipt lookup")
    normalized = replace_once(normalized, completion, old_return, "donor restore receipt completion")
    if normalized != baseline:
        raise RuntimeError("record_snapshots.go has additional donor differences; refusing to replace baseline logic")
    patched = replace_once(baseline, id_line, id_line + lookup, "restore receipt lookup insertion")
    patched = replace_once(patched, old_return, completion, "restore receipt write insertion")
    write_text(OUT, relative, patched)
    return {"source_sha256": digest(DONOR / relative), "candidate_sha256": digest(OUT / relative)}


def patch_prisma() -> None:
    path = "prisma/schema.prisma"
    schema = read_text(OUT, path)
    relations = [
        ("  recordSnapshots         RecordSnapshot[]\n", "  recordSnapshots         RecordSnapshot[]\n  mcpOAuthAuthorizationCodes McpOAuthAuthorizationCode[]\n  mcpOAuthGrants          McpOAuthGrant[]\n"),
        ("  recordSnapshots    RecordSnapshot[]\n", "  recordSnapshots    RecordSnapshot[]\n  mcpOAuthGrants     McpOAuthGrant[]\n  mcpOAuthAuthorizationCodes McpOAuthAuthorizationCode[]\n"),
        ("  recordSnapshots  RecordSnapshot[]\n", "  recordSnapshots  RecordSnapshot[]\n  mcpOAuthGrants   McpOAuthGrant[]\n  mcpOAuthAuthorizationCodes McpOAuthAuthorizationCode[]\n"),
        ("  bffSessions        BffSession[]\n", "  bffSessions        BffSession[]\n  mcpOAuthGrants    McpOAuthGrant[]\n  mcpOAuthAuthorizationCodes McpOAuthAuthorizationCode[]\n"),
    ]
    for index, (old, new) in enumerate(relations, 1):
        schema = replace_once(schema, old, new, f"MCP Prisma relation {index}")
    donor_schema = read_text(DONOR, path)
    models = function_block(donor_schema, "model McpOAuthClient {", "// Immutable legacy AI audit content.")
    schema = replace_once(schema, "// Immutable legacy AI audit content.", models + "// Immutable legacy AI audit content.", "MCP OAuth Prisma models")
    write_text(OUT, path, schema)


def link_local_node_modules() -> None:
    if not NODE_MODULES.is_dir():
        raise RuntimeError(f"local node_modules not found: {NODE_MODULES}")
    target_root = OUT / "node_modules"
    target_root.mkdir(exist_ok=True)
    for entry in NODE_MODULES.iterdir():
        if entry.name == "@growdesk":
            group = target_root / entry.name
            group.mkdir(exist_ok=True)
            for package in entry.iterdir():
                if package.name == "contracts":
                    destination = OUT / "packages/contracts"
                elif package.name in {"api", "worker", "scheduler"}:
                    destination = OUT / "apps" / package.name
                else:
                    destination = package
                link = group / package.name
                if not link.exists() and not link.is_symlink():
                    link.symlink_to(destination, target_is_directory=True)
            continue
        link = target_root / entry.name
        if not link.exists() and not link.is_symlink():
            link.symlink_to(entry, target_is_directory=entry.is_dir())


def main() -> None:
    baseline_hashes = copy_baseline()
    grafts: dict[str, dict[str, str]] = {}
    direct_files = [
        "internal/backend/mcp_oauth.go",
        "internal/backend/mcp_oauth_store.go",
        "internal/backend/mcp_oauth_store_test.go",
        "internal/backend/mcp_bridge.go",
        "internal/backend/mcp_bridge_test.go",
        "internal/backend/mcp_mutation_scope.go",
        "internal/backend/mcp_mutation_scope_test.go",
        "packages/contracts/src/mcp-oauth.ts",
        "packages/contracts/src/mcp-bridge.ts",
        "prisma/migrations/202610200027_mcp_oauth/migration.sql",
    ]
    for relative in direct_files:
        graft_file(relative, grafts)
    patch_backend()
    snapshot_patch = patch_snapshot_restore()
    patch_contract_sources()
    patch_prisma()

    # Build the workspace contract package against the candidate’s source,
    # while using already installed local dependencies through symlinks.
    link_local_node_modules()
    os.chdir(OUT)
    subprocess.run(["npm", "run", "--workspace=@growdesk/contracts", "build"], cwd=OUT, check=True)
    subprocess.run(["npm", "run", "backend:contracts:generate"], cwd=OUT, check=True)

    known_mismatches = []
    for relative in [
        "internal/backend/family_notification_content.go",
        "internal/backend/family_notification_content_test.go",
    ]:
        baseline_path = BASELINE / relative
        donor_path = DONOR / relative
        known_mismatches.append({
            "path": relative,
            "baseline_present": baseline_path.is_file(),
            "workspace_present": donor_path.is_file(),
            "status": "retained_from_baseline; workspace counterpart unavailable",
        })

    candidate_hashes = {}
    for path in OUT.rglob("*"):
        if not path.is_file() or path.is_symlink() or path.name == "manifest.json":
            continue
        candidate_hashes[path.relative_to(OUT).as_posix()] = digest(path)

    manifest = {
        "candidate": str(OUT),
        "baseline": str(BASELINE),
        "donor": str(DONOR),
        "baseline_files_copied": len(baseline_hashes),
        "baseline_sha256": baseline_hashes,
        "donor_files": grafts,
        "patch_sources": {"internal/backend/record_snapshots.go": snapshot_patch},
        "patch_targets": {
            relative: {
                "baseline_sha256": digest(BASELINE / relative),
                "candidate_sha256": digest(OUT / relative),
            }
            for relative in [
                "internal/backend/register.go",
                "internal/backend/server.go",
                "internal/backend/scope.go",
                "internal/backend/auth.go",
                "internal/backend/foundation_test.go",
                "internal/backend/mcp_mutation_scope.go",
                "internal/backend/food_plan.go",
                "internal/backend/supplement_catalog.go",
                "internal/backend/record_snapshots.go",
                "packages/contracts/src/routes.ts",
                "packages/contracts/src/all-routes.ts",
                "packages/contracts/src/index.ts",
                "prisma/schema.prisma",
                "contracts/openapi.json",
            ]
        },
        "candidate_sha256": candidate_hashes,
        "excluded": sorted(EXCLUDED_DIRS) + [".env*", "secret/credential/private-key filenames", "PEM/P12/PFX files"],
        "known_mismatches": known_mismatches,
        "actions": [
            "grafted MCP OAuth, OAuth store, bridge, MCP scope and tests",
            "added MCP-only UserSyncState->Family lock ordering for MCP writes",
            "added lockUser to deleteCurrentUser without importing LLM cleanup",
            "updated the contract inventory assertion for exactly five new MCP operations",
            "added MCP-only supplement create transaction receipt helper",
            "extracted food-plan transaction helper for true atomic batch reuse",
            "added five MCP OAuth/bridge contract routes and OAuth schema changes",
            "generated candidate OpenAPI from staged contracts; did not copy current OpenAPI wholesale",
            "preserved baseline notification-preference routes and baseline-only notification content files",
            "excluded LLM preference Go, schema, migration, and contract changes",
        ],
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "candidate": str(OUT),
        "manifest": str(OUT / "manifest.json"),
        "baseline_files_copied": len(baseline_hashes),
        "graft_count": len(grafts),
        "known_mismatches": known_mismatches,
    }, indent=2))


if __name__ == "__main__":
    main()
