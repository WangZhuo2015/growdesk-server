#!/usr/bin/python3
"""Launch the dedicated Go API with selected host settings forced."""

import json
import os
from pathlib import Path


STRIP_NAMES = Path(
    "/home/ubuntu/growdesk/push-releases/web-push-20261006/"
    "environment-strip-names.json"
)
TARGET = "/home/ubuntu/growdesk/mcp-releases/20261020/api/growdesk-api"

names = json.loads(STRIP_NAMES.read_text(encoding="utf-8"))
if not isinstance(names, list) or not all(
    isinstance(name, str) and name.isidentifier() and not name.startswith("VAPID_")
    for name in names
):
    raise SystemExit("invalid environment strip-name list")

env = dict(os.environ)
for name in names:
    env.pop(name, None)

# Keep database/authentication secrets injected by systemd. Strip stale
# listener/public-origin values, then bind only to this MCP loopback port.
for name in ("GROWDESK_ENV", "HOST", "PORT", "PUBLIC_BASE_URL"):
    env.pop(name, None)
env.update(
    {
        "GROWDESK_ENV": "production",
        "HOST": "127.0.0.1",
        "PORT": "3092",
        "PUBLIC_BASE_URL": "https://baby.zwang.fun",
    }
)

os.execve(TARGET, [TARGET], env)
