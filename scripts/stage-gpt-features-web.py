#!/usr/bin/env python3
"""Stage the GPT task delta on the verified unified settings source."""
import hashlib
import importlib.util
import json
from pathlib import Path, PurePosixPath
import shutil

ROOT = Path(__file__).resolve().parents[1]
WEB = Path('/home/ubuntu/Github/baby_panel_for_cecilia')
BASE = Path('/tmp/growdesk-unified-settings-web-20261023')
OUT = Path('/tmp/growdesk-gpt-features-web-20261023')
EVIDENCE = ROOT / 'evidence/tasks/GPT_FEATURE_SELECTION_20261023'
DONORS = [
    'components/ui/ChatGPTPlanControls.tsx',
    'components/ui/LlmFeaturePreferences.tsx',
    'lib/llm-preference-client-cache.ts',
    'lib/llm-preferences.ts',
    'lib/llm-context.ts',
    'lib/llm-provenance.ts',
    'lib/chatgpt-plan/task-adapter.ts',
    'lib/chatgpt-plan/core.d.mts',
    'lib/ai-daily-summary.ts',
    'lib/ai-tips.ts',
    'app/api/ai/parse-record/route.ts',
    'app/api/ai/parse-nutrition/route.ts',
    'app/api/growth/ocr/route.ts',
    'app/api/medical/ocr/route.ts',
    'app/api/agent/voice/route.ts',
    'tests/unit/llm-preferences-ui.test.mjs',
    'tests/unit/chatgpt-plan-task-adapter.test.ts',
    'tests/unit/llm-preferences.test.ts',
    'tests/unit/llm-provenance.test.ts',
]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    if OUT.exists():
        raise RuntimeError('refusing to overwrite a GPT task candidate')
    spec = importlib.util.spec_from_file_location('public_web_stager', ROOT / 'scripts/stage-llm-settings-web.py')
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    original = ROOT / 'evidence/tasks/UNIFIED_SETTINGS_PAGE_20261023/source-manifest.json'
    prior = json.loads(original.read_text())
    baseline = prior['sourceFiles']
    for relative, expected in baseline.items():
        path = PurePosixPath(relative)
        source = BASE / relative
        if path.is_absolute() or '..' in path.parts or not helper.allowed(relative):
            raise RuntimeError('unsafe prior manifest path')
        if source.is_symlink() or not source.resolve().is_relative_to(BASE) or sha(source) != expected:
            raise RuntimeError('prior verified source changed: ' + relative)
    for relative in DONORS:
        source = WEB / relative
        if not helper.allowed(relative) or source.is_symlink() or not source.is_file():
            raise RuntimeError('unsafe or missing GPT task donor: ' + relative)
    OUT.mkdir()
    for relative in baseline:
        destination = OUT / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(BASE / relative, destination)
    donors = {}
    for relative in DONORS:
        destination = OUT / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(WEB / relative, destination)
        donors[relative] = sha(destination)
    helper.copy_installed_tree(BASE / 'generated', OUT / 'generated', generated=True)
    helper.copy_installed_tree(BASE / 'node_modules', OUT / 'node_modules')
    helper.audit_candidate_tree(OUT)
    result = {
        'task': 'GPT_FEATURE_SELECTION_20261023', 'status': 'IMPLEMENTED_NOT_REVIEWED',
        'baseline': str(BASE), 'candidate': str(OUT), 'priorManifestSha256': sha(original),
        'baselineFiles': baseline, 'featureDonors': donors,
        'sourceFiles': {**baseline, **donors},
        'databaseMigrations': False, 'privateRuntimeFilesCopied': False,
        'privateDependencyCopies': True,
    }
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / 'source-manifest.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({'candidate': str(OUT), 'verifiedBaselineFiles': len(baseline), 'featureDonors': len(donors)}))


if __name__ == '__main__':
    main()
