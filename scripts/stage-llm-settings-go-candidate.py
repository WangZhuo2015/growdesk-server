#!/usr/bin/env python3
"""Stage an LLM preferences/claim delta on the existing MCP Go candidate.

The source manifest's file hashes are used as a constrained allowlist. Only
public Go, contract, migration, and test-runner paths are copied; this script
does not walk the candidate tree or read environment/config secrets.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path("/tmp/growdesk-mcp-candidate-20261020")
OUT = Path("/tmp/growdesk-llm-settings-candidate-20261023")
EVIDENCE = ROOT / "evidence/tasks/LLM_SETTINGS_GO_CANDIDATE_20261023"

ROOT_FILES = {
    "go.mod", "go.sum", "assets.go", "growth_assets.go", "knowledge_assets.go",
    "native_assets.go", "package.json", "package-lock.json",
    "tsconfig.json", "tsconfig.backend.json", "tsconfig.base.json",
    "prisma.config.ts",
}
EMBED_DATA_FILES = {
    "packages/domain/src/who-growth-standards.ts",
    "apps/api/src/knowledge/legacy-reference-data.ts",
    "apps/api/src/knowledge/books-data.ts",
}
SCRIPT_FILES = {
    "scripts/check-contracts.mjs",
    "scripts/contract-generator.mjs",
    "scripts/generate-contracts.mjs",
    "scripts/go-integration.py",
}
CONTRACT_SCRIPTS = {
    "scripts/check-contracts.mjs",
    "scripts/contract-generator.mjs",
    "scripts/generate-contracts.mjs",
    "scripts/go-integration.py",
}
DONOR_FILES = {
    "internal/backend/llm_preferences.go",
    "packages/contracts/src/llm-preferences.ts",
    "prisma/migrations/202610200026_llm_preferences/migration.sql",
    "scripts/go-mcp-oauth-integration.py",
}


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def allowed_source(relative: str) -> bool:
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts:
        return False
    if path.parts[0] in {"internal", "cmd"}:
        return path.suffix == ".go"
    if relative in EMBED_DATA_FILES:
        return True
    if len(path.parts) >= 3 and path.parts[:2] == ("native", "migrations"):
        return path.suffix == ".sql"
    if relative in ROOT_FILES | SCRIPT_FILES | {"contracts/openapi.json", "prisma/schema.prisma", "prisma/migrations/migration_lock.toml"}:
        return True
    if path.parts[0] == "packages" and len(path.parts) >= 3 and path.parts[1] == "contracts":
        if path.parts[2] == "src":
            return path.suffix == ".ts"
        return len(path.parts) == 3 and path.name in {"package.json", "tsconfig.json"}
    if path.parts[0] == "prisma" and len(path.parts) >= 3 and path.parts[1] == "migrations":
        return path.suffix == ".sql" and path.name == "migration.sql"
    return False


def verify_source_manifest() -> tuple[dict[str, Any], dict[str, str]]:
    manifest_path = SOURCE / "manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"source candidate manifest missing: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("candidate") != str(SOURCE):
        raise RuntimeError("source manifest does not identify the expected MCP candidate")
    parent_hashes = manifest.get("candidate_sha256")
    if not isinstance(parent_hashes, dict):
        raise RuntimeError("source manifest has no candidate_sha256 file allowlist")

    selected = {relative: value for relative, value in parent_hashes.items() if allowed_source(relative)}
    required = {
        "go.mod", "go.sum", "assets.go", "internal/backend/register.go",
        "internal/backend/contract.go", "internal/backend/foundation_test.go",
        "internal/backend/web_ai_sessions.go", "internal/backend/auth.go",
        "internal/backend/native_exports.go", "packages/contracts/src/all-routes.ts",
        "packages/contracts/src/index.ts", "packages/contracts/src/web-ai.ts",
        "contracts/openapi.json", "prisma/schema.prisma", "growth_assets.go",
        "knowledge_assets.go", "native_assets.go", *EMBED_DATA_FILES,
        "scripts/go-integration.py",
    }
    missing_entries = sorted(required - selected.keys())
    if missing_entries:
        raise RuntimeError("public allowlist misses required paths: " + ", ".join(missing_entries))
    if not any(path.startswith("native/migrations/") and path.endswith(".sql") for path in selected):
        raise RuntimeError("public allowlist is missing embedded native SQL migrations")

    for relative, expected in selected.items():
        source = SOURCE / relative
        if source.is_symlink() or not source.is_file():
            raise RuntimeError(f"manifest-listed public source is missing or linked: {relative}")
        actual = digest(source)
        if actual != expected:
            raise RuntimeError(f"public source hash differs from source manifest: {relative}")
    return manifest, selected


def replace_once(content: str, old: str, new: str, label: str) -> str:
    count = content.count(old)
    if count != 1:
        raise RuntimeError(f"expected exactly one {label} anchor, found {count}")
    return content.replace(old, new, 1)


def read_text(relative: str) -> str:
    return (OUT / relative).read_text(encoding="utf-8")


def write_text(relative: str, content: str) -> None:
    target = OUT / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def copy_verified_candidate_files(selected: dict[str, str]) -> dict[str, str]:
    copied: dict[str, str] = {}
    for relative, expected in sorted(selected.items()):
        source = SOURCE / relative
        target = OUT / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied[relative] = expected
    return copied


def copy_donor_file(relative: str, donor_hashes: dict[str, dict[str, str]]) -> None:
    source = ROOT / relative
    if not source.is_file() or source.is_symlink():
        raise RuntimeError(f"public donor source missing: {relative}")
    target = OUT / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    source_hash = digest(source)
    target_hash = digest(target)
    if source_hash != target_hash:
        raise RuntimeError(f"donor copy hash mismatch: {relative}")
    donor_hashes[relative] = {"source_sha256": source_hash, "candidate_sha256": target_hash}


def patch_backend() -> list[str]:
    changed: list[str] = []

    path = "internal/backend/register.go"
    content = read_text(path)
    write_text(path, replace_once(
        content,
        "\ts.registerAIRunCommands()\n",
        "\ts.registerAIRunCommands()\n\ts.registerLlmPreferences()\n",
        "LLM preferences registration",
    ))
    changed.append(path)

    path = "internal/backend/contract.go"
    content = read_text(path)
    write_text(path, replace_once(
        content,
        "func (r *Route) Validate(req *http.Request, params map[string]string, body Object) error {\n",
        "func (r *Route) Validate(req *http.Request, params map[string]string, body Object) error {\n"
        "\tif r.OperationID == \"upsertWebAiPreference\" {\n"
        "\t\t// Preferences reject owner and provider connection fields rather than normalizing them away.\n"
        "\t\tif err := rejectUnknownLlmPreferenceFields(body); err != nil {\n"
        "\t\t\treturn err\n"
        "\t\t}\n"
        "\t}\n",
        "strict preference field validation",
    ))
    changed.append(path)

    path = "internal/backend/foundation_test.go"
    content = read_text(path)
    write_text(path, replace_once(content, "if len(c.Routes) != 166 {", "if len(c.Routes) != 168 {", "route operation count"))
    changed.append(path)

    path = "internal/backend/web_ai_sessions.go"
    content = read_text(path)
    content = replace_once(
        content,
        "\treturn created(webAIMessageDTO(row))\n",
        "\tmessage := webAIMessageDTO(row)\n"
        "\tif claim, _ := body[\"claim\"].(bool); claim { message[\"created\"] = false }\n"
        "\treturn created(message)\n",
        "claim replay receipt",
    )
    content = replace_once(
        content,
        "\t\treturn Result{Status: http.StatusCreated, Body: envelope(webAIMessageDTO(row))}, nil\n",
        "\t\tmessage := webAIMessageDTO(row)\n"
        "\t\tif claim, _ := r.Body[\"claim\"].(bool); claim { message[\"created\"] = true }\n"
        "\t\treturn Result{Status: http.StatusCreated, Body: envelope(message)}, nil\n",
        "claim creation receipt",
    )
    write_text(path, content)
    changed.append(path)

    path = "internal/backend/auth.go"
    content = read_text(path)
    write_text(path, replace_once(
        content,
        "\tif tag.RowsAffected() == 0 {\n\t\treturn Result{}, notFound(\"User\", r.Principal.UserID)\n\t}\n",
        "\tif tag.RowsAffected() == 0 {\n\t\treturn Result{}, notFound(\"User\", r.Principal.UserID)\n\t}\n"
        "\tif _, err = tx.Exec(ctx, \"DELETE FROM llm_preferences WHERE user_id=$1\", r.Principal.UserID); err != nil {\n"
        "\t\treturn Result{}, err\n\t}\n",
        "soft-delete preference cleanup",
    ))
    changed.append(path)

    path = "internal/backend/native_exports.go"
    content = read_text(path)
    write_text(path, replace_once(
        content,
        '\tpayload := Object{"schemaVersion": 1, "user": userDTO(user), "families": pages, "generatedAt": iso(time.Now())}\n',
        "\tpreferences, err := many(ctx, tx, `SELECT jsonb_build_object(\n"
        "\t\t'feature',feature,'source',source,'profileId',profile_id,'modelId',model_id\n"
        "\t) FROM llm_preferences WHERE user_id=$1 ORDER BY feature ASC`, input.UserID)\n"
        "\tif err != nil {\n\t\treturn err\n\t}\n"
        '\tpayload := Object{"schemaVersion": 1, "user": userDTO(user), "llmPreferences": preferences, "families": pages, "generatedAt": iso(time.Now())}\n',
        "user export preferences",
    ))
    changed.append(path)
    return changed


def patch_contracts() -> list[str]:
    changed: list[str] = []
    path = "packages/contracts/src/all-routes.ts"
    content = read_text(path)
    content = replace_once(
        content,
        'import { WEB_AI_ROUTE_DEFINITIONS } from "./web-ai.js";\n',
        'import { WEB_AI_ROUTE_DEFINITIONS } from "./web-ai.js";\n'
        'import { LLM_PREFERENCE_ROUTE_DEFINITIONS } from "./llm-preferences.js";\n',
        "LLM preferences route import",
    )
    content = replace_once(
        content,
        "  ...WEB_AI_ROUTE_DEFINITIONS,\n",
        "  ...WEB_AI_ROUTE_DEFINITIONS,\n  ...LLM_PREFERENCE_ROUTE_DEFINITIONS,\n",
        "LLM preferences route spread",
    )
    write_text(path, content)
    changed.append(path)

    path = "packages/contracts/src/index.ts"
    content = read_text(path)
    write_text(path, replace_once(
        content,
        'export * from "./web-ai.js";\n',
        'export * from "./web-ai.js";\nexport * from "./llm-preferences.js";\n',
        "LLM preferences public contract export",
    ))
    changed.append(path)

    path = "packages/contracts/src/web-ai.ts"
    content = read_text(path)
    content = replace_once(
        content,
        "  image: Nullable(Type.String()), toolsJson: Nullable(Type.String()), createdAt: DateTimeString,\n",
        "  image: Nullable(Type.String()), toolsJson: Nullable(Type.String()), createdAt: DateTimeString,\n"
        "  created: Type.Optional(Type.Boolean()),\n",
        "claim creation response contract",
    )
    content = replace_once(
        content,
        "  toolsJson: Type.Optional(Nullable(Type.String({ maxLength: 200_000 }))),\n",
        "  toolsJson: Type.Optional(Nullable(Type.String({ maxLength: 200_000 }))),\n"
        "  claim: Type.Optional(Type.Boolean()),\n",
        "claim request contract",
    )
    write_text(path, content)
    changed.append(path)
    return changed


def patch_prisma() -> list[str]:
    path = "prisma/schema.prisma"
    content = read_text(path)
    content = replace_once(
        content,
        "  recordSnapshots         RecordSnapshot[]\n",
        "  recordSnapshots         RecordSnapshot[]\n  llmPreferences          LlmPreference[]\n",
        "LLM preference user relation",
    )
    model = '''model LlmPreference {
  userId    String   @map("user_id")
  feature   String   @db.VarChar(32)
  source    String   @db.VarChar(16)
  profileId String   @map("profile_id") @db.VarChar(100)
  modelId   String   @map("model_id") @db.VarChar(200)
  createdAt DateTime @default(now()) @map("created_at") @db.Timestamptz(3)
  updatedAt DateTime @default(now()) @map("updated_at") @db.Timestamptz(3)
  user      User     @relation(fields: [userId], references: [id], onDelete: Cascade)

  @@id([userId, feature], map: "llm_preferences_pkey")
  @@map("llm_preferences")
  @@schema("public")
}

'''
    content = replace_once(content, "model McpOAuthClient {", model + "model McpOAuthClient {", "LLM preference model")
    write_text(path, content)
    return [path]


def patch_local_node_modules() -> None:
    source_modules = ROOT / "node_modules"
    if not source_modules.is_dir():
        raise RuntimeError("local node_modules is required to generate contracts offline")
    target_root = OUT / "node_modules"
    target_root.mkdir(exist_ok=True)
    for entry in source_modules.iterdir():
        if entry.name == "@growdesk":
            group = target_root / entry.name
            group.mkdir(exist_ok=True)
            for package in entry.iterdir():
                destination = OUT / "packages/contracts" if package.name == "contracts" else package
                link = group / package.name
                if not link.exists() and not link.is_symlink():
                    link.symlink_to(destination, target_is_directory=True)
            continue
        link = target_root / entry.name
        if not link.exists() and not link.is_symlink():
            link.symlink_to(entry, target_is_directory=entry.is_dir())


def run_contract_generation() -> int:
    path = OUT / "contracts/openapi.json"
    if not path.is_file():
        raise RuntimeError("candidate OpenAPI contract is missing")
    config_paths: list[Path] = []
    for label in ("user", "global"):
        descriptor, filename = tempfile.mkstemp(prefix=f"growdesk-llm-{label}-npmrc-", dir="/tmp")
        os.close(descriptor)
        config_paths.append(Path(filename))
    clean_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/home/ubuntu"),
        "TMPDIR": "/tmp",
        "NPM_CONFIG_USERCONFIG": str(config_paths[0]),
        "NPM_CONFIG_GLOBALCONFIG": str(config_paths[1]),
        "NPM_CONFIG_OFFLINE": "true",
        "CI": "1",
    }
    try:
        subprocess.run(["npm", "run", "--workspace=@growdesk/contracts", "build"], cwd=OUT, env=clean_env, check=True)
        subprocess.run(["npm", "run", "backend:contracts:generate"], cwd=OUT, env=clean_env, check=True)
        subprocess.run(["npm", "run", "backend:contracts:check"], cwd=OUT, env=clean_env, check=True)
    finally:
        for config_path in config_paths:
            config_path.unlink(missing_ok=True)
    openapi = json.loads(path.read_text(encoding="utf-8"))
    operations = sum(
        1 for item in openapi.get("paths", {}).values()
        for method in ("get", "post", "put", "patch", "delete", "options", "head")
        if method in item
    )
    if operations != 168:
        raise RuntimeError(f"expected 168 OpenAPI operations after two preferences routes, got {operations}")
    return operations


def diff_for(changed: list[str]) -> str:
    output: list[str] = []
    for relative in sorted(set(changed)):
        before_path, after_path = SOURCE / relative, OUT / relative
        before = before_path.read_text(encoding="utf-8").splitlines(keepends=True) if before_path.is_file() else []
        after = after_path.read_text(encoding="utf-8").splitlines(keepends=True)
        output.extend(difflib.unified_diff(
            before, after,
            fromfile=f"a/{relative}" if before else "/dev/null",
            tofile=f"b/{relative}",
        ))
    return "".join(output)


def write_evidence(
    parent_manifest: dict[str, Any],
    verified: dict[str, str],
    donor_hashes: dict[str, dict[str, str]],
    changed: list[str],
    operations: int,
) -> None:
    evidence_manifest = {
        "candidate": str(OUT),
        "source_candidate": str(SOURCE),
        "source_manifest_sha256": digest(SOURCE / "manifest.json"),
        "source_manifest_publicfiles_field_present": "publicfiles" in parent_manifest,
        "verified_public_source_files": verified,
        "donor_files": donor_hashes,
        "changed_files": sorted(set(changed)),
        "openapi_operation_count": operations,
        "openapi_expected_operation_count": 168,
        "copied_scope": ["internal/**/*.go", "cmd/**/*.go", "go.mod", "go.sum", "assets.go and three Go embed declarations", "exact public datasets referenced by go:embed", "contracts/openapi.json", "packages/contracts source and workspace metadata", "Prisma schema and migration SQL", "contract and isolated Go integration scripts"],
        "not_copied": [".env/private/credential files", "binaries", "node_modules contents", "docs", "deploy", "unrelated apps and packages"],
    }
    (EVIDENCE / "SOURCE_MANIFEST.json").write_text(json.dumps(evidence_manifest, indent=2) + "\n", encoding="utf-8")
    (EVIDENCE / "MCP_BASELINE_MANIFEST.json").write_text((SOURCE / "manifest.json").read_text(encoding="utf-8"), encoding="utf-8")
    (EVIDENCE / "DIFF.patch").write_text(diff_for(changed), encoding="utf-8")

    candidate_hashes = dict(verified)
    for relative in set(changed) | set(DONOR_FILES):
        path = OUT / relative
        if path.is_file() and not path.is_symlink():
            candidate_hashes[relative] = digest(path)
    output_manifest = {
        "candidate": str(OUT),
        "parent_candidate": str(SOURCE),
        "parent_manifest_sha256": evidence_manifest["source_manifest_sha256"],
        "parent_candidate_sha256_manifest": parent_manifest.get("candidate_sha256", {}),
        "verified_public_source_files": verified,
        "donor_files": donor_hashes,
        "changed_files": sorted(set(changed)),
        "candidate_sha256": candidate_hashes,
        "route_operations": {"parent": 166, "candidate": operations},
        "manifest_note": "Parent MCP manifest has no publicfiles field. This manifest records only explicitly allowlisted public source paths; it does not claim a recursive scan of excluded files.",
    }
    (OUT / "manifest.json").write_text(json.dumps(output_manifest, indent=2) + "\n", encoding="utf-8")
    (EVIDENCE / "REPORT.md").write_text(
        "# LLM settings Go candidate\n\n"
        "状态：`IMPLEMENTED_NOT_REVIEWED`。\n\n"
        f"- MCP 输入候选：`{SOURCE}`。只从原 manifest 的哈希清单中选择并校验公开 Go/契约/迁移文件；未对候选全树做递归扫描。\n"
        "- 原 manifest 没有 `publicfiles` 字段；具体已校验路径与散列见 `SOURCE_MANIFEST.json`。\n"
        f"- 新候选：`{OUT}`。OpenAPI 计数：166 → {operations}。\n"
        "- 改动只覆盖 preferences handler/register/strict body check/contract/model/migration/export/soft-delete cleanup，以及 Web AI message claim 的 Go handler 与公开契约；既有 MCP 文件、passport/stream diagnostics 按源 manifest 保留。\n"
        "- 测试待补记：候选 `go test ./...`、Go 1.27 build、owned PostgreSQL/Redis preference HTTP + OS restart runner、MCP OAuth regression。\n"
        "- 未读取 `.env`/凭据/生产数据库，未部署、未提交，未调用外部付费 API。\n\n"
        "差异：`DIFF.patch`。来源和输出散列：`SOURCE_MANIFEST.json` 及候选根 `manifest.json`。\n",
        encoding="utf-8",
    )


def main() -> int:
    if OUT.exists() or EVIDENCE.exists():
        raise RuntimeError("staging destination or evidence directory already exists; refusing overwrite")
    if not SOURCE.is_dir():
        raise RuntimeError(f"MCP source candidate missing: {SOURCE}")
    parent_manifest, verified = verify_source_manifest()
    OUT.mkdir(parents=True)
    EVIDENCE.mkdir(parents=True)
    donor_hashes: dict[str, dict[str, str]] = {}
    try:
        copied_hashes = copy_verified_candidate_files(verified)
        for relative in sorted(DONOR_FILES):
            copy_donor_file(relative, donor_hashes)

        changed = patch_backend() + patch_contracts() + patch_prisma()
        migration = "prisma/migrations/202610200026_llm_preferences/migration.sql"
        if (OUT / "prisma/migrations/202610200027_mcp_oauth/migration.sql").is_file() is False:
            raise RuntimeError("MCP OAuth migration 027 was not preserved in the candidate")
        changed.append(migration)

        patch_local_node_modules()
        operations = run_contract_generation()
        changed.append("contracts/openapi.json")

        # Add explicitly staged donor files to the output hash map, preserving
        # untouched source hashes from the verified manifest allowlist.
        verified.update(copied_hashes)
        for relative in sorted(set(changed) | set(DONOR_FILES)):
            target = OUT / relative
            if target.is_file() and not target.is_symlink():
                verified[relative] = digest(target)

        write_evidence(parent_manifest, verified, donor_hashes, changed + sorted(DONOR_FILES), operations)
        print(json.dumps({
            "candidate": str(OUT),
            "evidence": str(EVIDENCE),
            "verified_public_source_file_count": len(copied_hashes),
            "donor_file_count": len(DONOR_FILES),
            "changed_file_count": len(set(changed) | set(DONOR_FILES)),
            "openapi_operations": operations,
            "parent_publicfiles_field": "publicfiles" in parent_manifest,
        }, indent=2))
        return 0
    except Exception:
        shutil.rmtree(OUT, ignore_errors=True)
        shutil.rmtree(EVIDENCE, ignore_errors=True)
        raise


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"stage failed: {type(error).__name__}: {error}", file=sys.stderr)
        raise
