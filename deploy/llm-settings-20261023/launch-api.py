#!/usr/bin/python3
"""Keep the deployed MCP runtime's environment policy and loopback listener."""
import hashlib
import json
import os
from pathlib import Path

strip_file = Path('/home/ubuntu/growdesk/llm-settings-releases/20261023/launchers/environment-strip-names.json')
raw = strip_file.read_bytes()
if hashlib.sha256(raw).hexdigest() != '678f3a7be6fab990f9e9064d1f6bdb4b09fb691c7af8e0bbc479b7b7c74408c7':
    raise SystemExit('environment strip-name checksum mismatch')
names = json.loads(raw)
if not isinstance(names, list) or not all(isinstance(name, str) and name.isidentifier() and not name.startswith('VAPID_') for name in names):
    raise SystemExit('invalid environment strip-name list')
env = dict(os.environ)
for name in names: env.pop(name, None)
env.update({'GROWDESK_ENV': 'production', 'HOST': '127.0.0.1', 'PORT': '3092',
    'PUBLIC_BASE_URL': 'https://baby.zwang.fun'})
target = '/home/ubuntu/growdesk/llm-settings-releases/20261023/api/growdesk-api'
os.execve(target, [target], env)
