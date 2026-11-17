#!/usr/bin/python3
"""Run the immutable Web release; credentials remain injected by systemd."""
import os

ROOT = '/home/ubuntu/growdesk/unified-settings-releases/20261023'
WEB_SOURCE = '/home/ubuntu/Github/baby_panel_for_cecilia'
target = ROOT + '/web/server.js'
# Preserve the existing administrator LLM_PROFILE override for default-model compatibility.
# Per-user saved feature choices take precedence in the request scope.
env = dict(os.environ)
env.update({
    'NODE_ENV': 'production', 'HOST': '127.0.0.1', 'HOSTNAME': '127.0.0.1', 'PORT': '3088',
    'GROWDESK_ENV': 'production', 'GROWDESK_ENABLED': 'true', 'GROWDESK_BACKEND': 'go',
    'GROWDESK_API_URL': 'http://127.0.0.1:3081', 'GROWDESK_GO_API_URL': 'http://127.0.0.1:3081',
    'GROWDESK_AI_SETTINGS_API_URL': 'http://127.0.0.1:3092',
    'GROWDESK_WEB_ORIGIN': 'https://baby.zwang.fun', 'PUBLIC_BASE_URL': 'https://baby.zwang.fun',
    'NEXT_PUBLIC_APP_URL': 'https://baby.zwang.fun', 'APP_URL': 'https://baby.zwang.fun',
    'BABY_PANEL_URL': 'https://baby.zwang.fun',
    'DATABASE_URL': 'file:/proc/growdesk-llm-web-legacy-disabled.sqlite',
    'LLM_PROFILES_FILE': WEB_SOURCE + '/llm-profiles.json',
    'CHATGPT_PLAN_FILE': WEB_SOURCE + '/.data/chatgpt-plan.json',
})
os.execve('/usr/bin/node', ['/usr/bin/node', target], env)
