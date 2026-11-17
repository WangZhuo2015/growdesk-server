#!/usr/bin/env python3
"""Create a public-source-only Web candidate; never build in the live .next.

The prior LLM source manifest defines the feature's donor scope. All remaining
tracked files come from Git HEAD, so unrelated dirty work is not published.
Runtime files, profiles, databases, env files and uploads are never opened.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile

ROOT = Path('/home/ubuntu/Github/baby_panel_for_cecilia')
OUT = Path('/tmp/growdesk-llm-settings-web-20261023')
EVIDENCE = Path(__file__).resolve().parents[1] / 'evidence/tasks/LLM_SETTINGS_PERSISTENCE_20261023'


def allowed(relative: str, *, installed: bool = False) -> bool:
    path = Path(relative)
    excluded_dirs = {'.data', '.git', '.next', 'backups', 'archive'}
    if not installed:
        excluded_dirs.add('node_modules')
    return not (path.is_absolute() or '..' in path.parts or any(
        part.startswith('.env') or part in excluded_dirs
        for part in path.parts
    ) or relative.startswith(('public/uploads/', 'evidence/'))
        or path.name == 'llm-profiles.json'
        or path.suffix in {'.db', '.sqlite', '.sqlite3', '.pem', '.key'})


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def copy_installed_tree(source: Path, target: Path, *, generated: bool = False) -> None:
    """Copy installed public code; no inode sharing or links out of this tree."""
    root = source.resolve()
    def ignore(directory, names):
        rejected = []
        for name in names:
            entry = Path(directory) / name
            relative = str(entry.relative_to(source))
            if not allowed(relative, installed=True):
                rejected.append(name)
                continue
            if entry.is_symlink() and not entry.resolve().is_relative_to(root):
                raise RuntimeError(f'installed tree link escapes its root: {relative}')
            if generated and entry.is_file() and entry.suffix not in {'.ts', '.js', '.mjs', '.json', '.node', '.wasm', '.prisma'}:
                raise RuntimeError(f'unexpected generated code filename: {relative}')
        return rejected
    shutil.copytree(source, target, ignore=ignore, symlinks=True)


def _is_next_route_code(parts: tuple[str, ...]) -> bool:
    if parts and parts[0] in {'app', 'pages'}:
        return True
    return any(parts[index:index + 3] in {('.next', 'server', 'app'), ('.next', 'server', 'pages')}
               for index in range(max(0, len(parts) - 2)))


def _has_path_sequence(parts: tuple[str, ...], sequence: tuple[str, ...]) -> bool:
    width = len(sequence)
    return any(parts[index:index + width] == sequence for index in range(max(0, len(parts) - width + 1)))


def _is_prisma_query_compiler_asset(parts: tuple[str, ...], name: str) -> bool:
    compiler_asset = name.startswith('query_compiler') and '.sqlite.' in name and name.endswith(
        ('.js', '.mjs', '.cjs', '.wasm')
    )
    prisma_runtime = (
        _has_path_sequence(parts, ('node_modules', 'prisma', 'build'))
        or _has_path_sequence(parts, ('node_modules', '@prisma', 'client', 'runtime'))
    )
    return compiler_asset and prisma_runtime


def _forbidden_candidate_path(relative: Path) -> str | None:
    """Return a reason when a relative candidate path names private/runtime data."""
    parts = tuple(part.lower() for part in relative.parts)
    route_code = _is_next_route_code(parts)
    if any(part.startswith('.env') for part in parts):
        return 'environment file or directory'
    if '.data' in parts or '.git' in parts:
        return 'private data or source-control directory'
    if parts and parts[0] == 'evidence':
        return 'evidence directory'
    dependency_tree = 'node_modules' in parts
    if not route_code and not dependency_tree and (
        _has_path_sequence(parts, ('public', 'uploads'))
        or parts[0:1] in {('uploads',), ('upload',)}
        or _has_path_sequence(parts, ('.next', 'standalone', 'uploads'))
        or _has_path_sequence(parts, ('data', 'archive'))
        or parts[0:1] in {('archive',), ('backups',)}
    ):
        return 'private upload or archived data directory'

    name = parts[-1] if parts else ''
    if name == 'llm-profiles.json' or name.startswith('llm-profiles.json.'):
        return 'LLM profile file'
    if name in {'.npmrc', '.pypirc', '.netrc', 'id_rsa', 'id_ed25519', 'credentials.json', 'service-account.json'}:
        return 'credential file'
    if name.endswith(('.pem', '.key', '.p12', '.pfx')):
        return 'private key or certificate bundle'
    if not _is_prisma_query_compiler_asset(parts, name) and (
        name.endswith(('.db', '.sqlite', '.sqlite3', '.db-wal', '.db-shm', '.db-journal',
                       '.sqlite-wal', '.sqlite-shm', '.sqlite-journal', '.sqlite3-wal',
                       '.sqlite3-shm', '.sqlite3-journal')) or any(
            marker in name for marker in ('.db.', '.sqlite.', '.sqlite3.')
        )
    ):
        return 'database file'
    return None


def audit_candidate_tree(candidate: Path) -> None:
    """Audit names and filesystem metadata only; never read candidate file contents.

    The ordinary .next tree, including standalone output, is allowed. The same
    private-data and link-boundary rules apply inside it as everywhere else.
    """
    root_stat = candidate.lstat()
    if not stat.S_ISDIR(root_stat.st_mode):
        raise RuntimeError('candidate root must be a real directory')
    root = candidate.resolve(strict=True)
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError as error:
            raise RuntimeError(f'cannot audit candidate directory: {directory.relative_to(root)}') from error
        for entry in entries:
            path = Path(entry.path)
            relative = path.relative_to(root)
            reason = _forbidden_candidate_path(relative)
            if reason:
                raise RuntimeError(f'candidate contains forbidden {reason}: {relative.as_posix()}')
            try:
                mode = entry.stat(follow_symlinks=False).st_mode
            except OSError as error:
                raise RuntimeError(f'cannot inspect candidate entry: {relative.as_posix()}') from error
            if stat.S_ISLNK(mode):
                try:
                    resolved = path.resolve(strict=True)
                except (OSError, RuntimeError) as error:
                    raise RuntimeError(f'candidate contains a broken or cyclic symlink: {relative.as_posix()}') from error
                if resolved == root or not resolved.is_relative_to(root):
                    raise RuntimeError(f'candidate symlink escapes its root: {relative.as_posix()}')
                target_relative = resolved.relative_to(root)
                target_reason = _forbidden_candidate_path(target_relative)
                if target_reason:
                    raise RuntimeError(f'candidate symlink targets forbidden {target_reason}: {relative.as_posix()}')
            elif stat.S_ISDIR(mode):
                pending.append(path)
            elif not stat.S_ISREG(mode):
                raise RuntimeError(f'candidate contains a special filesystem entry: {relative.as_posix()}')


def main() -> None:
    if OUT.exists():
        raise RuntimeError(f'refusing to overwrite existing candidate: {OUT}')
    tracked = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode().split('\0')
    names = [name for name in tracked if name and allowed(name)]
    # No real config is present in this archive. Preserve baseline dirty files
    # by reading their committed versions, rather than copying the worktree.
    archive = subprocess.check_output(['git', 'archive', '--format=tar', 'HEAD', '--', *names], cwd=ROOT)
    OUT.mkdir()
    baseline = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar:
            if not member.isfile() or not allowed(member.name):
                continue
            target = OUT / member.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tar.extractfile(member).read())
            baseline[member.name] = digest(target)

    source_manifest = json.loads((ROOT / 'evidence/tasks/LLM_FEATURE_PREFERENCES/SOURCE_MANIFEST.json').read_text())
    donors = {item['path'] for item in source_manifest['files']}
    donors.update({
        'lib/growdesk/client.ts', 'lib/growdesk/ai-settings-backend.ts',
        'lib/llm-preference-client-cache.ts',
        'tests/unit/llm-profile-location.test.ts', 'tests/unit/llm-settings-backend.test.ts',
        'tests/unit/llm-preferences-ui.test.mjs',
    })
    for directory in ['lib/chatgpt-plan', 'app/api/ai/chatgpt', 'tests/chatgpt']:
        donors.update(str(path.relative_to(ROOT)) for path in (ROOT / directory).rglob('*') if path.is_file())
    donors.update(str(path.relative_to(ROOT)) for path in (ROOT / 'tests/unit').glob('*chatgpt*.test.ts'))
    # Keep the main runtime's OAuth/MCP routing fence unchanged; dedicated MCP
    # routes continue to use their existing independent deployment on 3091.
    donors.discard('lib/growdesk/bridge-policy.ts')
    grafts = {}
    for name in sorted(donors):
        source = ROOT / name
        if not allowed(name) or source.is_symlink() or not source.is_file():
            raise RuntimeError(f'unsafe or missing feature donor: {name}')
        destination = OUT / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        grafts[name] = digest(destination)
    policy = OUT / 'lib/growdesk/bridge-policy.ts'
    text = policy.read_text()
    anchor = '  "/api/ai/chat": ["GET", "POST"],\n'
    assert text.count(anchor) == 1
    policy.write_text(text.replace(anchor, anchor + '  "/api/ai/preferences": ["GET", "PUT"],\n  "/api/ai/chatgpt": ["GET", "POST"],\n'))
    grafts['lib/growdesk/bridge-policy.ts'] = digest(policy)
    # Generated Prisma code contains no database state and is needed by the
    # retained legacy imports. Copy installed generated code only, no DB files.
    copy_installed_tree(ROOT / 'generated', OUT / 'generated', generated=True)
    # Next resolves packages by realpath. Private copies keep the build inside
    # this candidate and cannot modify installed dependency inodes.
    copy_installed_tree(ROOT / 'node_modules', OUT / 'node_modules')
    audit_candidate_tree(OUT)
    manifest = {
        'source_head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'candidate': str(OUT), 'baseline': baseline, 'feature_donors': grafts,
        'excluded': ['.env*', 'llm-profiles.json', '.data', 'business databases', 'uploads', 'backups', 'unrelated worktree changes'],
        'runtime': 'explicit LLM_PROFILES_FILE + CHATGPT_PLAN_FILE; shared backend only',
    }
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / 'web-source-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(json.dumps({'candidate': str(OUT), 'baseline_files': len(baseline), 'feature_donors': len(grafts)}))


if __name__ == '__main__':
    main()
