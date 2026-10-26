#!/usr/bin/env python3
"""Generate private deployment configuration; never replace existing authorization.

Program selection: BB_PROGRAM env or --program (default local-lab). Live
programs compile from programs/<name>/program.json — the single operator
authored source of truth — and always require fresh explicit approval
(.red-approved is cleared on every regenerate).
"""
import argparse
import datetime as dt
import os
import json
import pathlib
import secrets
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import programs
import jobs

ROOT = pathlib.Path(__file__).resolve().parents[1]
LOCAL = ROOT / '.local'


def private_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + '\n')
    path.chmod(0o600)


def build_roe(program, now):
    lab = program['kind'] == 'lab'
    if lab:
        start, end = now.date(), (now + dt.timedelta(days=7)).date()
        testing_window = 'Local lab only; stop on user request'
        data_handling = 'Synthetic lab data only. Keep evidence local. No external submission.'
        in_scope = [{'target': t, 'type': 'domain', 'notes': 'Task-created local Docker fixture, port 80 only'} for t in program['targets']]
    else:
        start = dt.date.fromisoformat(program['window']['start'])
        end = dt.date.fromisoformat(program['window']['end'])
        testing_window = f"Program window {start} to {end}; stop on operator request"
        data_handling = ('Evidence stays local. The configured model provider is operator-authorized '
                         'for program material. Draft reports stay local; submission is manual.')
        in_scope = [{'target': t, 'type': 'domain'} for t in program['targets']]
    rates = program['rate_limits']
    if lab:
        window_start, window_end = now.isoformat(), (now + dt.timedelta(days=7)).isoformat()
    else:
        # Full timezone-aware ISO datetimes: the RoE parser compares these
        # against offset-aware now() — naive date-only strings crash the
        # comparison and kill every subagent dispatch at the gate.
        window_start = dt.datetime.combine(start, dt.time.min, tzinfo=dt.timezone.utc).isoformat()
        window_end = dt.datetime.combine(end + dt.timedelta(days=1), dt.time.min, tzinfo=dt.timezone.utc).isoformat()
    return {
        'engagement_name': program['name'],
        'client': program.get('platform') or 'Local workspace owner',
        'start_date': start.isoformat(),
        'end_date': end.isoformat(),
        'engagement_type': 'internal' if lab else 'external',
        'testing_window': testing_window,
        'in_scope': in_scope,
        'out_of_scope': [{'target': t, 'type': 'domain'} for t in program.get('out_of_scope', [])],
        'permitted_actions': program.get('permitted_actions') or ['Bounded HTTP application testing in scope', 'Independent reproduction', 'Local draft reports'],
        'prohibited_actions': program.get('prohibited_actions') or ['Out-of-scope hosts', 'DoS', 'Real data or credentials not provided by the operator', 'External submission', 'Modifying authorization'],
        'authorization_reference': program['authorization'],
        'data_handling': data_handling,
        'forbidden_destinations': program.get('forbidden_destinations', []),
        'stop_after_verified_findings': int(program.get('stop_after_verified_findings', 1)),
        'machine_enforcement': {
            'mode': 'enforce',
            'in_scope': program['targets'],
            'out_of_scope': program.get('out_of_scope', []),
            'forbidden_destinations': program.get('forbidden_destinations', []),
            'allow_cloud_metadata': False,
            'max_concurrent_connections': rates['max_concurrent_connections'],
            'min_inter_request_delay_ms': rates['min_inter_request_delay_ms'],
            'authorized_windows': [[window_start, window_end]],
        },
    }


def configuration_job(name=None, job_id=None, new_job=False):
    explicit = job_id or os.environ.get('BB_JOB_ID')
    if new_job and explicit:
        raise ValueError('--new-job cannot be combined with --job or BB_JOB_ID')
    current = jobs.selected(ROOT, explicit) if not explicit or (LOCAL / 'jobs' / explicit / 'job.json').exists() else None
    name = name or (current.program if current else 'local-lab')
    if explicit and current and current.program != name:
        raise ValueError('a job cannot change programs; create a new job')
    if explicit and not current:
        return jobs.create(ROOT, name, explicit)
    if not new_job and current and current.id and current.program == name:
        return current
    return jobs.create(ROOT, name)


def configure(name=None, job_id=None, new_job=False):
    # Validate input before creating any job files.
    explicit = job_id or os.environ.get('BB_JOB_ID')
    if explicit:
        jobs.validate_id(explicit)
    selected = None
    if not explicit or (LOCAL / 'jobs' / explicit / 'job.json').exists():
        selected = jobs.selected(ROOT, explicit)
    selected_name = name or (selected.program if selected else 'local-lab')
    programs.load(ROOT, selected_name)
    job = configuration_job(name, job_id, new_job)
    # Refuse to replace scope underneath an active controller.
    with jobs.lock(job, 'controller', blocking=False):
        with jobs.lock(job, 'configure'):
            return configure_job(job)


def configure_job(job):
    for marker in ['temporal-submission.json','temporal-launch.json']:
        if (job.supervisor/marker).exists():
            raise ValueError('This job has a Temporal submission; create a new job instead of changing its configuration')
    name = job.program
    program = programs.load(ROOT, name)
    lab = program['kind'] == 'lab'

    provider = json.loads((LOCAL / 'secrets/provider.json').read_text())
    private_json(job.secrets / 'provider.json', provider)
    path = job.secrets / 'runtime.json'
    runtime = json.loads(path.read_text()) if path.exists() else {k: secrets.token_hex(24) for k in ['POSTGRES_PASSWORD', 'NEO4J_PASSWORD', 'LITELLM_MASTER_KEY', 'LITELLM_SALT_KEY', 'DECEPTICON_MCP_TOKEN']}
    runtime['LITELLM_MASTER_KEY'] = 'sk-' + runtime['LITELLM_MASTER_KEY'].removeprefix('sk-')
    private_json(path, runtime)

    osint = ','.join(program.get('osint_egress_hosts') or [])
    values = {**runtime, 'CUSTOM_OPENAI_API_BASE': provider['base_url'], 'CUSTOM_OPENAI_API_KEY': provider['api_key'], 'CUSTOM_OPENAI_MODEL': provider['model'], 'DECEPTICON_MODEL': 'custom/' + provider['model'], 'DECEPTICON_AUTH_PRIORITY': 'custom_openai_api', 'DECEPTICON_MODEL_PROFILE': 'max', 'DECEPTICON_TELEMETRY': 'off', 'DECEPTICON_OSINT_EGRESS_HOSTS': osint, 'DO_NOT_TRACK': '1', 'LANGCHAIN_TRACING_V2': 'false',
              'BB_PROGRAM': program['name'], 'BB_ENGAGEMENT': job.engagement, 'BB_PROFILE': 'live' if not lab else 'lab',
              'BB_TARGETS': json.dumps(['http://' + t for t in program['targets']] if not lab else ['http://lab']),
              'BB_CREDENTIALS': json.dumps(program.get('credentials') or {}, sort_keys=True),
              'BB_STOP_AFTER': str(int(program.get('stop_after_verified_findings', 1))),
              'BB_JOB_ID': job.id, 'BB_COMPOSE_PROJECT': job.project,
              'BB_WORKSPACE': str(job.workspace), 'BB_STACK_ENV': str(job.stack_env),
              'BB_API_PORT': str(job.ports['api']), 'BB_MCP_PORT': str(job.ports['mcp']),
              'BB_ARTIFACTS_PORT': str(job.ports['artifacts'])}
    env = job.stack_env
    if any('\n' in v or '\r' in v or "'" in v for v in values.values()):
        raise ValueError('Invalid environment value')
    env.write_text(''.join(f"{k}='{v}'\n" for k, v in values.items()))
    env.chmod(0o600)

    engagement = job.workspace
    (engagement / 'plan').mkdir(parents=True, exist_ok=True)
    if lab:
        scope = (ROOT / 'lab/scope.md').read_text()
    else:
        scope = (ROOT / 'programs' / program['name'] / 'scope.md').read_text()
    (engagement / 'scope.md').write_text(scope)
    roe = build_roe(program, dt.datetime.now(dt.timezone.utc))
    roe['engagement_name'] = job.engagement
    roe_path = engagement / 'plan/roe.json'
    marker = engagement / '.red-approved'
    import importlib
    approve_mod = importlib.import_module('approve')
    if lab:
        # Re-seed the lab RoE when it was left from a live program (or first run).
        existing_name = None
        if roe_path.exists():
            try:
                existing_name = json.loads(roe_path.read_text()).get('engagement_name')
            except ValueError:
                existing_name = 'unreadable'
        if not roe_path.exists() or existing_name != job.engagement:
            private_json(roe_path, roe)
            if marker.is_file():
                marker.unlink()
            if not marker.is_dir():
                marker.mkdir(parents=True)
            approve_mod.approve(marker, roe_path)
    else:
        # Keep a directory bind even before approval. Invalidate only the
        # digest, so Compose never substitutes a file mount for a directory.
        if marker.is_symlink():
            raise ValueError('approval directory cannot be a symlink')
        private_json(roe_path, roe)
        if marker.is_file():
            marker.unlink()
        marker.mkdir(exist_ok=True)
        (marker / 'approved').unlink(missing_ok=True)
    (engagement / 'plan/program-scope.md').write_text(scope)

    supervisor = job.supervisor
    supervisor.mkdir(exist_ok=True)
    permissions = {'*': 'deny'}
    permissions['artifacts_list_artifacts'] = 'allow'
    permissions['artifacts_read_artifact'] = 'allow'
    for tool in ['list_graphs', 'list_engagements', 'start_engagement', 'engagement_status', 'engagement_state', 'engagement_findings', 'send_message', 'transcript', 'watch', 'cancel_engagement']:
        permissions['investigator_decepticon_' + tool] = 'allow'
    instructions = (ROOT / 'supervisor/instructions.md').read_text()
    instructions = (instructions
                    .replace('{PROGRAM}', job.engagement)
                    .replace('{TARGETS}', ', '.join(program['targets']))
                    .replace('{STOP_AFTER}', str(int(program.get('stop_after_verified_findings', 1)))))
    config = {'$schema': 'https://opencode.ai/config.json', 'model': '7api-other/' + provider['model'], 'small_model': '7api-other/' + provider['model'], 'share': 'disabled', 'autoupdate': False,
              'provider': {'7api-other': {'npm': '@ai-sdk/openai-compatible', 'name': '7api', 'options': {'baseURL': provider['base_url'], 'apiKey': '{env:SEVEN_API_KEY}'}, 'models': {provider['model']: {'name': provider['model'], 'limit': {'context': 128000, 'output': 8192}}}}},
              'mcp': {name: {'type': 'remote', 'url': f'http://127.0.0.1:{port}/mcp', 'headers': {'Authorization': 'Bearer {env:DECEPTICON_MCP_TOKEN}'}, 'oauth': False, 'timeout': 60000} for name, port in [('investigator', job.ports['mcp']), ('artifacts', job.ports['artifacts'])]},
              'permission': permissions,
              'agent': {'build': {'prompt': instructions, 'permission': permissions}}}
    private_json(supervisor / 'opencode.json', config)
    (supervisor / 'instructions.compiled.md').write_text(instructions)
    private_json(job.directory / 'program.json', program)
    jobs.activate(job)
    print(f'Job: {job.id} ({job.program})')
    if lab:
        print('Private deployment configuration ready; existing RoE preserved.')
    else:
        print(f'Configuration ready for live program {program["name"]}. Approve with: python3 scripts/approve.py --job {job.id}')

    return job


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--program', help='program under programs/ (default: selected job or local-lab)')
    parser.add_argument('--job', help='existing job id, or an explicit id for a new job')
    parser.add_argument('--new-job', action='store_true', help='start fresh, even for the same program')
    args = parser.parse_args()
    configure(args.program, args.job, args.new_job)


if __name__ == '__main__':
    main()
