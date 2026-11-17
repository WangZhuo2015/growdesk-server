from __future__ import annotations
import importlib.util
import os
from pathlib import Path
import re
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
config_dir: Path | None = None
baseline_dir: Path | None = None
exit_code = 1
try:
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    baseline_dir = Path(tempfile.mkdtemp(prefix='growdesk-llm-server-final-head-source-', dir='/tmp')).resolve()
    archive = baseline_dir / 'head-prisma.tar'
    with archive.open('wb') as stream:
        subprocess.run(['git', 'archive', '--format=tar', 'HEAD', 'prisma/schema.prisma', 'prisma/migrations'], cwd=root, stdout=stream, check=True)
    subprocess.run(['tar', '-xf', str(archive), '-C', str(baseline_dir)], check=True)
    archive.unlink()

    owned.start()
    admin_sql = (
        'CREATE DATABASE test_growdesk_shadow_current OWNER test_runner;\n'
        'CREATE DATABASE test_growdesk_shadow_baseline OWNER test_runner;\n'
    )
    owned.run([
        'docker', 'exec', '-i', '-e', 'PGPASSWORD=' + owned.admin_password,
        owned.pg, 'psql', '-X', '-v', 'ON_ERROR_STOP=1', '-U', 'postgres', '-d', 'test_bootstrap',
    ], admin_sql)
    pg_port = owned.port(owned.pg, 5432)
    primary_url = f'postgresql://{owned.role}:{owned.password}@127.0.0.1:{pg_port}/{owned.database}?schema=public&sslmode=disable'
    config_dir = Path(tempfile.mkdtemp(prefix='growdesk-prisma-compare-config-', dir='/tmp')).resolve()
    env = dict(owned.env)
    env.pop('TEST_DATABASE_URL', None)
    env.pop('SHADOW_DATABASE_URL', None)
    env['DATABASE_URL'] = primary_url

    def compare(label: str, migrations: Path, schema: Path, shadow_name: str) -> tuple[int, str, Path]:
        shadow_url = f'postgresql://{owned.role}:{owned.password}@127.0.0.1:{pg_port}/{shadow_name}?schema=public&sslmode=disable'
        config = config_dir / f'{label}.prisma.config.ts'
        config.write_text(
            'export default {\n'
            f'  schema: {str(schema)!r},\n'
            f'  migrations: {{ path: {str(migrations)!r} }},\n'
            '  datasource: { url: process.env.DATABASE_URL, shadowDatabaseUrl: process.env.SHADOW_DATABASE_URL },\n'
            '};\n'
        )
        config.chmod(0o600)
        command_env = dict(env, SHADOW_DATABASE_URL=shadow_url)
        result = subprocess.run([
            'npx', 'prisma', 'migrate', 'diff',
            '--from-migrations', str(migrations), '--to-schema', str(schema),
            '--exit-code', '--config', str(config),
        ], cwd=root, env=command_env, capture_output=True, text=True, check=False)
        raw = (result.stdout + result.stderr).strip() + '\n'
        output = Path(f'/tmp/growdesk-llm-server-final-drift-{label}.txt')
        output.write_text(raw)
        normalized = re.sub(r'(?m)^Loaded Prisma config from .*\r?\n', '', raw)
        normalized = normalized.replace(str(root), '<repo>').replace(str(baseline_dir), '<head-source>')
        normalized = re.sub(r'\s+$', '', normalized) + '\n'
        changes = len(re.findall(r'^\[\*\] Changed the ', normalized, flags=re.M))
        llm_diff = bool(re.search(r'(?i)llm_preferences', normalized))
        print(f'{label}: exit={result.returncode}; changed_tables={changes}; llm_preferences_in_diff={str(llm_diff).lower()}; output={output}', flush=True)
        return result.returncode, normalized, output

    print(f'baseline_head={commit}', flush=True)
    print(f'baseline_source={baseline_dir}', flush=True)
    print('OwnedEnvironment: Docker PostgreSQL 18 + Redis 8; current and HEAD migration histories use distinct owned shadow databases.', flush=True)
    current = compare('current', root / 'prisma/migrations', root / 'prisma/schema.prisma', 'test_growdesk_shadow_current')
    baseline = compare('baseline', baseline_dir / 'prisma/migrations', baseline_dir / 'prisma/schema.prisma', 'test_growdesk_shadow_baseline')
    same = current[1] == baseline[1]
    print(f'normalized_diff_identical={str(same).lower()}', flush=True)
    print(f'drift_reproduced_from_HEAD={str(same and current[0] == 2 and baseline[0] == 2).lower()}', flush=True)
    if same and current[0] == 2 and baseline[0] == 2:
        exit_code = 2
    elif current[0] == 0 and baseline[0] == 0 and same:
        exit_code = 0
    else:
        exit_code = 1
except Exception as error:
    print(f'Owned drift baseline comparison failed: {type(error).__name__}', file=sys.stderr, flush=True)
    exit_code = 1
finally:
    try:
        owned.close()
    except Exception as error:
        print(f'OwnedEnvironment cleanup issue: {type(error).__name__}', file=sys.stderr, flush=True)
        exit_code = 1
    if config_dir is not None:
        shutil.rmtree(config_dir, ignore_errors=True)
print(f'Owned drift baseline comparison exit={exit_code}', flush=True)
sys.exit(exit_code)
