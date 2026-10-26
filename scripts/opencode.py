#!/usr/bin/env python3
"""Run the pinned OpenCode with project-local settings and private environment."""
import json
import os
import pathlib
import subprocess
import sys

ROOT=pathlib.Path(__file__).resolve().parents[1]

def environment():
    env=os.environ.copy()
    provider=json.loads((ROOT/'.local/secrets/provider.json').read_text())
    runtime=json.loads((ROOT/'.local/secrets/runtime.json').read_text())
    env.update(SEVEN_API_KEY=provider['api_key'],DECEPTICON_MCP_TOKEN=runtime['DECEPTICON_MCP_TOKEN'],
        OPENCODE_CONFIG=str(ROOT/'.local/supervisor/opencode.json'),
        OPENCODE_DISABLE_AUTOUPDATE='1',OPENCODE_DISABLE_SHARE='1',
        OPENCODE_DISABLE_CLAUDE_CODE='1',OPENCODE_DISABLE_EXTERNAL_SKILLS='1',
        OPENCODE_PURE='1',DO_NOT_TRACK='1')
    for key,part in [('XDG_CONFIG_HOME','config'),('XDG_DATA_HOME','data'),('XDG_CACHE_HOME','cache'),('XDG_STATE_HOME','state')]:
        env[key]=str(ROOT/'.local/opencode'/part)
    return env

def command(args):
    return [str(ROOT/'.local/opencode/node_modules/.bin/opencode'), *args]

if __name__=='__main__':
    raise SystemExit(subprocess.call(command(sys.argv[1:]),env=environment(),cwd=ROOT/'.local/supervisor'))
