#!/usr/bin/env python3
"""Detach the built public-source candidate and bind it to its source manifest."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path('/tmp/growdesk-gpt-features-web-20261023')
OUT = Path('/tmp/growdesk-gpt-features-web-detached-20261023')
EVIDENCE = ROOT / 'evidence/tasks/GPT_FEATURE_SELECTION_20261023'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    if OUT.exists():
        raise RuntimeError('refusing to overwrite a detached artifact')
    source_manifest = EVIDENCE / 'source-manifest.json'
    manifest = json.loads(source_manifest.read_text())
    for relative, expected in manifest['sourceFiles'].items():
        if sha(SOURCE / relative) != expected:
            raise RuntimeError('candidate source changed: ' + relative)
    spec = importlib.util.spec_from_file_location('stager', ROOT / 'scripts/stage-llm-settings-web.py')
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    helper.audit_candidate_tree(SOURCE / '.next/standalone')
    shutil.copytree(SOURCE / '.next/standalone', OUT, symlinks=True)
    shutil.copytree(SOURCE / '.next/static', OUT / '.next/static', dirs_exist_ok=True)
    if (SOURCE / 'public').exists():
        shutil.copytree(SOURCE / 'public', OUT / 'public', dirs_exist_ok=True)
    native = Path('node_modules/@libsql/linux-arm64-gnu')
    if not (OUT / native).exists():
        helper.copy_installed_tree(SOURCE / native, OUT / native)
    for relative, expected in manifest['featureDonors'].items():
        destination = OUT / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SOURCE / relative, destination)
        if sha(destination) != expected:
            raise RuntimeError('artifact donor changed: ' + relative)
    helper.audit_candidate_tree(OUT)
    files, links = {}, {}
    for path in sorted(OUT.rglob('*')):
        relative = path.relative_to(OUT).as_posix()
        if path.is_symlink():
            links[relative] = path.readlink().as_posix()
        elif path.is_file():
            files[relative] = sha(path)
    result = {'candidate': str(OUT), 'files': files, 'links': links,
              'metadataAudit': 'PASS', 'sourceManifestSha256': sha(source_manifest)}
    (EVIDENCE / 'artifact-manifest.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({'candidate': str(OUT), 'files': len(files), 'links': len(links)}))


if __name__ == '__main__':
    main()
