"""Local GrowDesk backups. No automatic expiration or deletion of snapshots."""
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import boto3
from botocore.config import Config

ROOT = Path('/var/backups/growdesk')
PG = ['docker', 'exec', '-i', '-u', 'postgres', 'growdesk-postgres-1']
BUCKET = 'growdesk-preview'


def require(ok, label):
    if not ok:
        raise RuntimeError(label)


def sha(file):
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True, separators=(',', ':')))


def client():
    creds = Path(os.environ['CREDENTIALS_DIRECTORY'])
    return boto3.client('s3', endpoint_url='http://127.0.0.1:59000',
                        aws_access_key_id=(creds/'admin').read_text().strip(),
                        aws_secret_access_key=(creds/'password').read_text().strip(),
                        region_name='us-east-1', config=Config(
                            proxies={}, signature_version='s3v4',
                            s3={'addressing_style': 'path'}, retries={'max_attempts': 2}))


def catalog():
    sql = """SELECT json_build_array(object_key, byte_size, trim(sha256), purpose, created_at::date)
             FROM public.attachments WHERE status='ready' AND deleted_at IS NULL"""
    output = subprocess.check_output(PG + ['psql', '-XqAt', '-v', 'ON_ERROR_STOP=1',
                                           '-d', 'growdesk', '-c', 'BEGIN READ ONLY;'+sql+';COMMIT'])
    return [json.loads(line) for line in output.splitlines()]


def restore_check(path):
    with path.open('rb') as f:
        subprocess.run(PG + ['pg_restore', '--exit-on-error', '--file=/dev/null'],
                       stdin=f, check=True, stdout=subprocess.DEVNULL)


def database(stage):
    target = stage/'growdesk.dump'
    with target.open('xb') as f:
        subprocess.run(PG + ['pg_dump', '--format=custom', '--lock-wait-timeout=30s',
                             '--dbname=growdesk'], stdout=f, check=True)
    require(target.stat().st_size > 0, 'empty dump')
    restore_check(target)
    print('dump parsed, bytes', target.stat().st_size)
    return {'sha256': sha(target)}


def snapshots(kind):
    return sorted((ROOT/kind).glob('20*T*Z'))


def manifest(folder):
    path = folder/'manifest.json'
    require(sha(path) == (folder/'SHA256').read_text().strip(), 'manifest checksum')
    return json.loads(path.read_bytes())


def check_blob(row):
    digest = row['sha256']
    require(len(digest) == 64 and all(x in '0123456789abcdef' for x in digest), 'invalid digest')
    file = ROOT/'objects'/digest
    require(file.stat().st_size == row['size'] and sha(file) == digest, 'object checksum')


def fetch(s3, key, tag, size, stage):
    reply = s3.get_object(Bucket=BUCKET, Key=key, IfMatch=tag)
    tmp = stage/'download'
    with reply['Body'] as body, tmp.open('xb') as f:
        shutil.copyfileobj(body, f)
    require(tmp.stat().st_size == size, 'short read')
    result = dict(size=size, sha256=sha(tmp), etag=tag,
                  mime=reply.get('ContentType'), metadata=reply.get('Metadata', {}))
    dest = ROOT/'objects'/result['sha256']
    if dest.exists():
        check_blob(result)
    else:
        os.link(tmp, dest)
    tmp.unlink()
    return result


def signature(key, digest):
    return hashlib.sha256((key+'\0'+digest).encode()).hexdigest()


def reconcile(rows, objects):
    baseline = set(json.loads((ROOT/'known-missing.json').read_bytes()))
    history = snapshots('minio')
    if history:
        baseline.intersection_update(manifest(history[-1])['known_missing'])
    absent = set()
    for key, size, digest, _, _ in rows:
        sig = signature(key, digest)
        if key not in objects:
            require(sig in baseline, 'new missing attachment')
            absent.add(sig)
        else:
            require((size, digest) == (objects[key]['size'], objects[key]['sha256']),
                    'database object mismatch')
    print('ready', len(rows), 'known missing', len(absent))
    return sorted(absent)


def inventory(s3):
    for page in s3.get_paginator('list_objects_v2').paginate(Bucket=BUCKET):
        yield from page.get('Contents', [])


def hourly(stage):
    s3 = client()
    # A database outage must not prevent copying the bucket.
    try:
        rows = catalog()
    except (subprocess.CalledProcessError, OSError):
        rows = None
    history = snapshots('minio')
    previous = manifest(history[-1])['files'] if history else {}
    files = {}
    downloaded = 0
    for item in inventory(s3):
        key, tag, size = item['Key'], item['ETag'], item['Size']
        old = previous.get(key)
        if old and old['etag'] == tag and old['size'] == size and old['modified'] == item['LastModified'].isoformat():
            check_blob(old)
            files[key] = old
        else:
            files[key] = fetch(s3, key, tag, size, stage)
            files[key]['modified'] = item['LastModified'].isoformat()
            downloaded += 1
    print('objects', len(files), 'downloaded', downloaded)
    try:
        require(rows is not None, 'attachment catalog unavailable')
        return {'files': files, 'known_missing': reconcile(rows, files)}
    except RuntimeError as exc:
        # Keep the other objects recoverable even during a partial storage incident.
        baseline = manifest(history[-1])['known_missing'] if history else json.loads((ROOT/'known-missing.json').read_bytes())
        return {'files': files, 'known_missing': baseline, 'incident': str(exc)}


def verify():
    checked = set()
    index = ROOT/'snapshots.log'
    for line in index.read_text().splitlines():
        kind, stamp, digest = line.split()
        require(sha(ROOT/kind/stamp/'manifest.json') == digest, 'indexed snapshot missing or changed')
    for kind, max_age in [('postgres', 27*3600), ('minio', 2*3600)]:
        history = snapshots(kind)
        require(history and time.time()-history[-1].stat().st_mtime < max_age, 'missing or stale '+kind)
        for folder in history:
            data = manifest(folder)
            if kind == 'postgres':
                require(sha(folder/'growdesk.dump') == data['sha256'], 'dump checksum')
            else:
                for row in data['files'].values():
                    if row['sha256'] not in checked:
                        check_blob(row)
                        checked.add(row['sha256'])
        print(kind, 'snapshots checked', len(history))
        if kind == 'postgres':
            restore_check(history[-1]/'growdesk.dump')
    s3 = client()
    rows = catalog()
    live = {}
    for item in inventory(s3):
        reply = s3.get_object(Bucket=BUCKET, Key=item['Key'], IfMatch=item['ETag'])
        with reply['Body'] as f:
            digest = hashlib.sha256()
            for chunk in iter(lambda: f.read(131072), b''):
                digest.update(chunk)
        live[item['Key']] = {'sha256': digest.hexdigest(), 'size': item['Size']}
        if item['LastModified'].timestamp() < history[-1].stat().st_mtime - 60:
            require(item['Key'] in data['files'] and data['files'][item['Key']]['sha256'] == digest.hexdigest(),
                    'live object missing from latest backup')
    reconcile(rows, live)
    print('unique blobs checked', len(checked), 'live objects checked', len(live))


def run(kind):
    os.umask(0o077)
    with (ROOT/'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if kind == 'verify':
            return verify()
        require(shutil.disk_usage(ROOT).free > 2*1024**3, 'less than 2 GiB free')
        stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            stage = Path(tmp)/'snapshot'
            stage.mkdir()
            data = {'postgres': database, 'minio': hourly}[kind](stage)
            write_json(stage/'manifest.json', data)
            (stage/'SHA256').write_text(sha(stage/'manifest.json')+'\n')
            stage.rename(ROOT/kind/stamp)
            with (ROOT/'snapshots.log').open('a') as index:
                print(kind, stamp, sha(ROOT/kind/stamp/'manifest.json'), file=index)
                index.flush()
                os.fsync(index.fileno())
        print('published', kind, stamp)
        require('incident' not in data, data.get('incident'))


if __name__ == '__main__':
    try:
        run(sys.argv[1])
    except Exception as e:
        print('Backup failure:', type(e).__name__, str(e) if type(e) is RuntimeError else '',
              file=sys.stderr)
        sys.exit(1)
