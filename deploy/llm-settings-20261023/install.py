#!/usr/bin/env python3
"""Prepare/apply this reviewed immutable release. No credential files are read.

Rollback removes only the two new, hash-matched unit drop-ins; additive table
and journal remain so saved user settings are never destroyed by rollback.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import time
import urllib.request

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / 'deploy/llm-settings-20261023'
RELEASE = Path('/home/ubuntu/growdesk/llm-settings-releases/20261023')
WEB = Path('/tmp/growdesk-llm-settings-web-detached-20261023')
API = Path('/tmp/growdesk-llm-settings-candidate-20261023/growdesk-api')
EVIDENCE = REPO / 'evidence/tasks/LLM_SETTINGS_PERSISTENCE_20261023'
API_SHA = '18e40d3b0f9b02499a9beb43f4d408b53412fa62dd39cd04a2f9b2bdbb20cff4'
OLD_API_SHA = 'd4c63c0b364217706553d1a71d65860f90c54a07fe778f761da042e050fbd81e'
MAIN_API_SHA = 'f0bf9f85bc7e347a2aca6024bbbc846bdbe9d43c5cb710e9092e2a466c802462'
UNITS = {
    'growdesk-mcp-api.service': 'api-override.conf',
    'baby-panel.service': 'web-override.conf',
}
FIXED_ASSETS = {
    'migration.sql': '0100f90e85aa2824d208a970ee2fa36a41a19429d03b6159545c54723717dca1',
    'launchers/launch-api.py': '6fef9521ebd93a797636c88a1cfb2229ccff20e1b13085aad334e4c96de3704b',
    'launchers/launch-web.py': '7cdbcc4e0c21aaa8b3ed04d0f8a167a41915d2945385c6fa5e9c3629a1b411d5',
    'launchers/environment-strip-names.json': '678f3a7be6fab990f9e9064d1f6bdb4b09fb691c7af8e0bbc479b7b7c74408c7',
    'launchers/api-override.conf': '342cf5102571731cc5c271dac2c26ff77024567cb007ceec658304278b59de25',
    'launchers/web-override.conf': '752ece1b334255dd090e0d2f7419d8a63fa8ca6784f10258976ec9a8eb25d23a',
}
WEB_TREE_SHA = '642af5eac1bfba53113254475c595e9991e861d813fd7891345b95e3be314f9e'
WEB_LINKS = {
    '.next/node_modules/@prisma/client-2c3a283f134fdcb6': '../../../node_modules/@prisma/client',
    '.next/node_modules/@libsql/client-6da938047d5fc1cd': '../../../node_modules/@libsql/client',
    '.next/node_modules/@earendil-works/pi-ai-5e96b54476ded9ea': '../../../node_modules/@earendil-works/pi-ai',
    '.next/node_modules/@earendil-works/pi-agent-core-5d200ad36c59a00e': '../../../node_modules/@earendil-works/pi-agent-core',
}
BASE_COMMANDS = {
    'growdesk-mcp-api.service': ('/home/ubuntu/growdesk/mcp-releases/20261020/launchers/launch-api.py',
        '/home/ubuntu/growdesk/mcp-releases/20261020/launchers/launch-api.py'),
    'baby-panel.service': ('/usr/bin/node', '/usr/bin/node .next/standalone/server.js'),
}


def run(args, **kwargs):
    return subprocess.run(args, check=True, text=True, capture_output=True, **kwargs).stdout.strip()


def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()


def safe_relative(value):
    if not isinstance(value, str) or not value or '\\' in value:
        raise RuntimeError('invalid manifest path')
    path = PurePosixPath(value)
    if path.is_absolute() or any(p in ('', '.', '..') for p in value.split('/')):
        raise RuntimeError('invalid manifest path')
    return path


def inventory(root, links):
    """Inspect metadata before hashing any file; allow only four pinned links."""
    if root.is_symlink() or not root.is_dir(): raise RuntimeError('unsafe artifact root')
    files, actual_links = set(), {}
    for directory, dirs, names in os.walk(root, followlinks=False):
        for name in [*dirs, *names]:
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            safe_relative(relative)
            if path.is_symlink():
                if not path.resolve(strict=True).is_relative_to(root.resolve()):
                    raise RuntimeError('artifact link escapes root: ' + relative)
                actual_links[relative] = os.readlink(path)
            elif path.is_file(): files.add(relative)
            elif not path.is_dir(): raise RuntimeError('special artifact file: ' + relative)
    if actual_links != links: raise RuntimeError('artifact link set differs from the reviewed set')
    return files


def verify_web(root, manifest):
    for relative, value in manifest.items():
        safe_relative(relative)
        if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
            raise RuntimeError('invalid manifest checksum')
    if inventory(root, WEB_LINKS) != set(manifest):
        raise RuntimeError('Web file set differs from the reviewed manifest')
    actual = {relative: sha(root / relative) for relative in sorted(manifest)}
    if actual != manifest: raise RuntimeError('Web artifact checksum differs')
    tree = hashlib.sha256(''.join(k+'\0'+v+'\n' for k,v in actual.items()).encode()).hexdigest()
    if tree != WEB_TREE_SHA: raise RuntimeError('Web artifact is not the pinned reviewed tree')


def save_receipt(receipt):
    target = RELEASE / 'deployment-receipt.json'
    temporary = target.with_suffix('.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(receipt, stream, indent=2); stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
    os.replace(temporary, target)
    fd = os.open(RELEASE, os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)


def snapshot():
    # This property list deliberately excludes Environment and credentials.
    return {unit: run(['systemctl', 'show', unit, '-p', 'MainPID', '-p', 'ExecStart', '-p', 'ActiveState'])
        for unit in [*UNITS, 'growdesk-api.service', 'growdesk-mcp-web.service']}


def dropin(unit):
    return Path('/etc/systemd/system') / (unit + '.d') / '90-llm-settings-20261023.conf'


def verify_release():
    manifest = json.loads((RELEASE / 'artifact-manifest.json').read_text())
    for relative in manifest: safe_relative(relative)
    web_files = {key[4:]: value for key, value in manifest.items() if key.startswith('web/')}
    expected_files = {'web/' + key for key in web_files} | set(FIXED_ASSETS) | {'api/growdesk-api'}
    if set(manifest) != expected_files: raise RuntimeError('unexpected release manifest entries')
    actual_files = inventory(RELEASE, {'web/' + key: value for key,value in WEB_LINKS.items()})
    if actual_files - {'artifact-manifest.json', 'deployment-receipt.json', 'deployment-receipt.tmp', 'migration-result.log'} != expected_files:
        raise RuntimeError('unexpected release files')
    verify_web(RELEASE / 'web', web_files)
    for relative, expected in FIXED_ASSETS.items():
        if manifest[relative] != expected: raise RuntimeError('reviewed asset pin differs: ' + relative)
    for relative, expected in manifest.items():
        path = RELEASE / relative
        if path.is_symlink() or sha(path) != expected:
            raise RuntimeError('release artifact differs: ' + relative)
    if sha(RELEASE / 'api/growdesk-api') != API_SHA:
        raise RuntimeError('candidate API checksum differs')


def prepare():
    if RELEASE.exists(): raise RuntimeError('refusing to overwrite an existing release')
    if sha(API) != API_SHA: raise RuntimeError('API candidate checksum differs')
    web_manifest = json.loads((EVIDENCE / 'web-artifact-manifest.json').read_text())
    verify_web(WEB, web_manifest['files'])
    for relative, expected in FIXED_ASSETS.items():
        source = REPO / 'deploy/llm-preferences-admin-migrate.sql' if relative == 'migration.sql' else CONFIG / PurePosixPath(relative).name
        if source.is_symlink() or sha(source) != expected: raise RuntimeError('source review pin differs: ' + relative)
    RELEASE.mkdir(parents=True)
    shutil.copytree(WEB, RELEASE / 'web', symlinks=True)
    (RELEASE / 'api').mkdir(); shutil.copy2(API, RELEASE / 'api/growdesk-api')
    (RELEASE / 'launchers').mkdir()
    for name in ['launch-api.py', 'launch-web.py', 'environment-strip-names.json', *UNITS.values()]:
        shutil.copy2(CONFIG / name, RELEASE / 'launchers' / name)
    shutil.copy2(REPO / 'deploy/llm-preferences-admin-migrate.sql', RELEASE / 'migration.sql')
    manifest = {str(path.relative_to(RELEASE)): sha(path) for path in sorted(RELEASE.rglob('*'))
        if path.is_file() and not path.is_symlink()}
    (RELEASE / 'artifact-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    verify_release()
    print('PREPARED ' + str(RELEASE))


def health(port):
    for _ in range(80):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/health/ready', timeout=2) as response:
                if response.status == 200: return
        except OSError: pass
        time.sleep(.25)
    raise RuntimeError('API not ready on ' + str(port))


def verify_baseline(unit):
    raw = run(['systemctl', 'show', unit, '-p', 'ExecStart', '--value'])
    pairs = re.findall(r'\bpath=([^;]+); argv\[\]=([^;]+);', raw)
    if len(pairs) != 1 or tuple(v.strip() for v in pairs[0]) != BASE_COMMANDS[unit]:
        raise RuntimeError('service ExecStart baseline differs: ' + unit)


def command_from_snapshot(value):
    pairs = re.findall(r'\bpath=([^;]+); argv\[\]=([^;]+);', value)
    if len(pairs) != 1: raise RuntimeError('ambiguous service command')
    return tuple(v.strip() for v in pairs[0])


def atomic_install(unit, name):
    verify_baseline(unit)
    target = dropin(unit)
    run(['sudo', '-n', 'mkdir', '-p', str(target.parent)])
    # Publish a completely fsynced file via link(2), which fails if the target
    # already exists. A crash cannot leave a half-written target drop-in.
    content = (RELEASE / 'launchers' / name).read_text()
    if hashlib.sha256(content.encode()).hexdigest() != FIXED_ASSETS['launchers/' + name]:
        raise RuntimeError('drop-in review pin changed before installation')
    code = '''import os,secrets,sys
from pathlib import Path
p=Path(sys.argv[1]); fd=os.open(p.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
temporary='.'+p.name+'.'+secrets.token_hex(8)
try:
 out=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644,dir_fd=fd)
 with os.fdopen(out,'w') as f: f.write(sys.stdin.read()); f.flush(); os.fsync(f.fileno())
 os.link(temporary,p.name,src_dir_fd=fd,dst_dir_fd=fd,follow_symlinks=False)
 os.fsync(fd)
finally:
 try: os.unlink(temporary,dir_fd=fd)
 finally: os.close(fd)
'''
    run(['sudo', '-n', '/usr/bin/python3', '-c', code, str(target)],
        input=content)


def rollback(receipt):
    errors = []
    for unit in reversed(receipt.get('intended', [])):
        target = dropin(unit)
        try:
            if target.exists() or target.is_symlink():
                if target.is_symlink() or sha(target) != FIXED_ASSETS['launchers/' + UNITS[unit]]:
                    errors.append(unit + ': foreign drop-in retained'); continue
                run(['sudo', '-n', 'rm', '--', str(target)])
            # Retry both steps even after a prior attempt removed the file.
            # systemd may still hold the candidate command until reload works.
            run(['sudo', '-n', 'systemctl', 'daemon-reload'])
            verify_baseline(unit)
            run(['sudo', '-n', 'systemctl', 'restart', unit])
            if unit == 'growdesk-mcp-api.service':
                run(['sudo', '-n', 'systemctl', 'start', 'growdesk-mcp-web.service'])
        except Exception as error:
            errors.append(unit + ': ' + type(error).__name__)
    try: receipt['after'] = snapshot()
    except Exception as error: errors.append('snapshot: ' + type(error).__name__)
    receipt.update(status='PARTIAL_ROLLBACK' if errors else 'ROLLED_BACK', rollbackErrors=errors)
    save_receipt(receipt)


def apply():
    verify_release()
    if sha(Path('/home/ubuntu/growdesk/bin/growdesk-api')) != MAIN_API_SHA:
        raise RuntimeError('primary API changed; refusing deployment')
    if sha(Path('/home/ubuntu/growdesk/mcp-releases/20261020/api/growdesk-api')) != OLD_API_SHA:
        raise RuntimeError('MCP baseline changed; refusing deployment')
    before = snapshot()
    for unit in UNITS:
        verify_baseline(unit)
        if dropin(unit).exists() or dropin(unit).is_symlink(): raise RuntimeError('release drop-in already exists')
    receipt = {'status': 'PREPARED', 'before': before, 'release': str(RELEASE), 'intended': []}
    save_receipt(receipt)
    # Explicit local administration, metadata/DDL only; no live test tenants.
    try:
        migration_output = run(['sudo', '-n', 'docker', 'exec', '-u', 'postgres', '-i', 'growdesk-postgres-1',
            'psql', '-X', '-v', 'ON_ERROR_STOP=1', '-v', 'target_db=growdesk', '-v', 'app_role=growdesk',
            '-U', 'postgres', '-d', 'growdesk', '-f', '-'], input=(RELEASE / 'migration.sql').read_text())
    except subprocess.CalledProcessError as error:
        # This fixed SQL accesses schema/ACL/journal metadata only. Preserve its
        # rejection diagnostic; no service has been modified at this point.
        (RELEASE / 'migration-result.log').write_text((error.stdout or '') + (error.stderr or ''))
        receipt.update(status='MIGRATION_REJECTED', migrationExit=error.returncode)
        save_receipt(receipt)
        raise
    (RELEASE / 'migration-result.log').write_text(migration_output + '\n')
    try:
        for unit, name in UNITS.items():
            receipt['intended'].append(unit)
            receipt['status'] = 'INSTALLING'
            save_receipt(receipt)  # Written before atomic create: recover even after SIGKILL.
            atomic_install(unit, name)
            run(['sudo', '-n', 'systemctl', 'daemon-reload'])
            run(['sudo', '-n', 'systemctl', 'restart', unit])
            if unit == 'growdesk-mcp-api.service':
                health(3092)
                # The existing MCP Web Requires this API; systemd may stop it
                # during API restart. Start is a no-op if it is already active.
                run(['sudo', '-n', 'systemctl', 'start', 'growdesk-mcp-web.service'])
            else:
                for _ in range(80):
                    try:
                        with urllib.request.urlopen('http://127.0.0.1:3088/', timeout=2) as response:
                            if response.status == 200: break
                    except OSError: pass
                    time.sleep(.25)
                else: raise RuntimeError('new Web failed readiness')
        after = snapshot()
        if before['growdesk-api.service'] != after['growdesk-api.service']:
            raise RuntimeError('primary API changed during deployment')
        mcp_web = 'growdesk-mcp-web.service'
        if command_from_snapshot(before[mcp_web]) != command_from_snapshot(after[mcp_web]) or 'ActiveState=active' not in after[mcp_web]:
            raise RuntimeError('MCP Web original command or readiness changed')
        receipt['mcpWebDependencyRestarted'] = before[mcp_web].splitlines()[0] != after[mcp_web].splitlines()[0]
        receipt.update(status='DEPLOYED', after=after)
        print('DEPLOYED ' + str(RELEASE))
    except BaseException:
        rollback(receipt)
        raise
    finally:
        save_receipt(receipt)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(); parser.add_argument('action', choices=['prepare', 'apply', 'recover'])
    args = parser.parse_args()
    RELEASE.parent.mkdir(parents=True, exist_ok=True)
    with (RELEASE.parent / '.llm-settings-install.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == 'prepare': prepare()
        elif args.action == 'apply': apply()
        else:
            verify_release()
            receipt = json.loads((RELEASE / 'deployment-receipt.json').read_text())
            if receipt.get('status') not in {'PREPARED', 'INSTALLING', 'PARTIAL_ROLLBACK'}:
                raise RuntimeError('release does not need crash recovery')
            rollback(receipt)
