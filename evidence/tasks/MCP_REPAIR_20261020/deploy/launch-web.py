#!/usr/bin/python3
"""Launch the isolated Next MCP adapter against the Go loopback API."""

import os


TARGET = "/home/ubuntu/growdesk/mcp-releases/20261020/web/standalone/server.js"
NODE = "/usr/bin/node"

env = dict(os.environ)

# Do not inherit the old Web backend, URL, port, or database settings. The
# dummy SQLite URL is a guardrail; shared mode must use Go and reject legacy
# Prisma access before opening a database connection. Preserve other Web
# feature configuration, including keys used by the existing MCP tools.
forced_names = (
    "NODE_ENV",
    "HOST",
    "HOSTNAME",
    "PORT",
    "GROWDESK_ENV",
    "GROWDESK_ENABLED",
    "GROWDESK_BACKEND",
    "GROWDESK_API_URL",
    "GROWDESK_GO_API_URL",
    "GROWDESK_WEB_ORIGIN",
    "PUBLIC_BASE_URL",
    "NEXT_PUBLIC_APP_URL",
    "APP_URL",
    "BABY_PANEL_URL",
    "DATABASE_URL",
)
for name in forced_names:
    env.pop(name, None)
env.update(
    {
        "NODE_ENV": "production",
        "HOST": "127.0.0.1",
        "HOSTNAME": "127.0.0.1",
        "PORT": "3091",
        "GROWDESK_ENV": "production",
        "GROWDESK_ENABLED": "true",
        "GROWDESK_BACKEND": "go",
        "GROWDESK_API_URL": "http://127.0.0.1:3092",
        "GROWDESK_GO_API_URL": "http://127.0.0.1:3092",
        "GROWDESK_WEB_ORIGIN": "https://baby.zwang.fun",
        "PUBLIC_BASE_URL": "https://baby.zwang.fun",
        "NEXT_PUBLIC_APP_URL": "https://baby.zwang.fun",
        "APP_URL": "https://baby.zwang.fun",
        "BABY_PANEL_URL": "https://baby.zwang.fun",
        "DATABASE_URL": "file:/tmp/growdesk-mcp-web-disabled.sqlite",
    }
)

os.execve(NODE, [NODE, TARGET], env)
