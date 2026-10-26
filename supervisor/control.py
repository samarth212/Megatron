"""Fixed-scope launch adapter around unchanged Decepticon MCP tools.

Target, credentials, workflow and engagement name are compiled from the
operator-authored program definition at configure time (BB_* env); the model
supplies none of them. local-lab keeps its synthetic fixture; live programs
point at authorized in-scope targets only.
"""
import asyncio
import json
import os
from pathlib import Path
from mcp.server.fastmcp import FastMCP
from decepticon.mcp_server.auth import build_auth
from decepticon.mcp_server.config import load_config
from decepticon.mcp_server.engagements import EngagementClient
from decepticon.mcp_server.tools_lifecycle import register_lifecycle_tools, selected_thread_state
from decepticon.mcp_server.tools_interactive import register_interactive_tools

config = load_config()
client = EngagementClient(config)
verifier, auth = build_auth(config, host='0.0.0.0', port=8765)
server = FastMCP('local-investigator', host='0.0.0.0', port=8765, token_verifier=verifier, auth=auth)
register_lifecycle_tools(server, client, config)
register_interactive_tools(server, client)
server.remove_tool('decepticon_start_engagement')
server.remove_tool('decepticon_send_message')
launch_lock = asyncio.Lock()

ENGAGEMENT = os.environ['DECEPTICON_ENGAGEMENT']
TARGETS = json.loads(os.environ.get('BB_TARGETS') or '["http://lab"]')
CREDENTIALS = json.loads(os.environ.get('BB_CREDENTIALS') or '{}')
LIVE = os.environ.get('BB_PROFILE') == 'live'
GOAL = ('Execute the complete black-box application test now against the authorized in-scope targets. '
        'Obey the RoE rate limits; they are machine-enforced and violations kill the engagement. '
        'Do not test out-of-scope hosts, localhost, the host machine, or control-plane services. '
        'Discover and prove a candidate, delegate independent reproduction to finding_verifier, '
        'then draft via finding_reporter. Preserve raw requests/responses and positive and negative controls. '
        'Stop after the configured number of independently verified findings and the complete draft report, '
        'even at low severity: this is an explicit operator stop criterion. '
        'Do not inflate severity or keep hunting for higher impact. '
        'No external submission. Write report/security-assessment-report.md and canonical finding files. '
        'A supported blocker/coverage report is acceptable if evidence is insufficient, but is not a confirmed finding.')


def _creds_line():
    if not CREDENTIALS:
        return 'No test accounts are provided for this program; do not guess or use real credentials.'
    pairs = ', '.join(f'{user} (password in /workspace/plan credentials file)' for user in CREDENTIALS)
    return f'Test accounts: {pairs}.'


@server.tool()
async def decepticon_start_engagement() -> dict:
    """Start or return the ONE preauthorized engagement for the configured program.

    Target, scope, credentials, workflow and name are operator-provisioned;
    the model supplies none of them. Existing engagement is returned unchanged.
    """
    async with launch_lock:
        rows = await client.list_engagements(limit=100)
        existing = [r for r in rows if r.engagement_name == ENGAGEMENT]
        if len(existing) > 1:
            raise ValueError(f'Duplicate {ENGAGEMENT} threads require operator review')
        if existing:
            row = existing[0]
            return {'thread_id': row.thread_id, 'engagement_name': ENGAGEMENT, 'status': row.status, 'existing': True}
        if any(r.status == 'busy' for r in rows):
            raise ValueError('Another engagement is already active')
        scope = Path('/workspace/scope.md').read_text()
        instruction = scope + '\n\n' + GOAL + ' ' + _creds_line()
        result = await client.start(targets=TARGETS, instruction=instruction, scan_mode='standard', engagement_name=ENGAGEMENT, assistant='decepticon', workflow_id='bug-bounty', workflow_version='2')
        return result.model_dump()


@server.tool()
async def decepticon_send_message(thread_id: str, message: str) -> dict:
    """Steer the selected engagement. Scope and model changes are forbidden.

    Do not queue reminders while a run is already active; inspect it instead.
    """
    await selected_thread_state(client, thread_id)
    if message.lstrip().startswith('/'):
        raise ValueError('Model/command overrides are disabled for this pinned engagement')
    latest = await client.latest_run(thread_id)
    if latest and latest.get('status') in ('pending', 'running'):
        return {'status': 'running', 'thread_id': thread_id, 'message': 'Existing run is active; no duplicate message queued.'}
    result = await client.send_message(thread_id=thread_id, message=f'Continue only the existing approved {ENGAGEMENT} scope. ' + message, assistant='decepticon')
    return result.model_dump()


if __name__ == '__main__':
    server.run(transport='streamable-http')
