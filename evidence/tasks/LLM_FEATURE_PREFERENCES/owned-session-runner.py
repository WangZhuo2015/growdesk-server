from __future__ import annotations
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile

root = Path('/home/ubuntu/Github/growdesk-server')
spec = importlib.util.spec_from_file_location('growdesk_owned_go_integration', root / 'scripts/go-integration.py')
if spec is None or spec.loader is None:
    raise RuntimeError('cannot load OwnedEnvironment')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
owned = module.OwnedEnvironment()
owned.role = 'test_runner'
owned.database = 'test_growdesk_integration'
run_dir: Path | None = None
exit_code = 1
try:
    owned.start()
    pg_port = owned.port(owned.pg, 5432)
    redis_port = owned.port(owned.containers[1], 6379)
    run_dir = Path(tempfile.mkdtemp(prefix='growdesk-integration-', dir='/tmp')).resolve()
    manifest = run_dir / 'environment.json'
    manifest.write_text(json.dumps({
        'directory': str(run_dir), 'pgPort': pg_port, 'redisPort': redis_port,
        'token': secrets.token_hex(16), 'database': owned.database,
        'user': owned.role, 'password': owned.password,
    }))
    manifest.chmod(0o600)
    env = dict(owned.env)
    env.pop('TEST_DATABASE_URL', None)
    env['BOOT02_RUN_FILE'] = str(manifest)
    print('OwnedEnvironment: isolated Docker PostgreSQL 18 + Redis 8; migrations applied; running the Web AI session integration file.', flush=True)
    result = subprocess.run(
        ['node', '--import', 'tsx', '--test', 'tests/integration/web-ai-session-regression.test.ts'],
        cwd=root, env=env, check=False,
    )
    exit_code = result.returncode
except Exception as error:
    print(f'OwnedEnvironment integration setup failed: {type(error).__name__}', file=sys.stderr, flush=True)
    exit_code = 1
finally:
    try:
        owned.close()
    except Exception as error:
        print(f'OwnedEnvironment cleanup issue: {type(error).__name__}', file=sys.stderr, flush=True)
        exit_code = 1
    if run_dir is not None:
        shutil.rmtree(run_dir, ignore_errors=True)
print(f'OwnedEnvironment Web AI session integration exit={exit_code}', flush=True)
sys.exit(exit_code)
