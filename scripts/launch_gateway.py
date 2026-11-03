"""Prepare bounded gateways from an operator profile, never a previous job."""
import json
from pathlib import Path
import time

import jobs

IMAGE = 'python@sha256:70729b46c69b4f1e97c4822c1af3df53a1476cf5ddc6c087c0c10bc3a5678c2f'


def prepare(job, profile, provider):
    directory = job.directory / 'gateway'
    if directory.exists():
        raise ValueError('Gateway already exists; counters and deadlines cannot be reset')
    directory.mkdir(mode=0o700)
    state = directory / 'state'
    state.mkdir(mode=0o700)
    source = job.root / 'deployment/gateways/seedmoney_readonly.py'
    (directory / 'gateways.py').write_bytes(source.read_bytes())
    config = {**profile['limits'], 'public_key': profile['public_key'],
        'provider_base': provider['base_url'], 'model': provider['model'],
        'min_inter_request_delay_ms': json.loads((job.directory/'program.json').read_text())['rate_limits']['min_inter_request_delay_ms']}
    jobs.atomic_json(directory / 'config.json', config)
    replacements = {'CUSTOM_OPENAI_API_BASE': 'http://model-cap/v1',
        'DECEPTICON_LLM_MAX_TOKENS': '4096', 'DECEPTICON_LLM_TIMEOUT_SECONDS': '100', 'LITELLM_LOG': 'ERROR'}
    lines = [line for line in job.stack_env.read_text().splitlines()
        if line.partition('=')[0] not in replacements]
    lines += [f"{key}='{value}'" for key, value in replacements.items()]
    job.stack_env.write_text('\n'.join(lines) + '\n')
    service = lambda mode, networks: {
        'image': IMAGE, 'command': ['python', '/config/gateways.py'],
        'environment': {'GATEWAY_MODE': mode},
        'volumes': [f'{directory}:/config:ro', f'{state}:/state'],
        'networks': networks, 'cap_drop': ['ALL'], 'read_only': True,
        'mem_limit': '128m', 'sysctls': {'net.ipv4.ip_forward': '0'},
        'healthcheck': {'test': ['CMD', 'python', '-c',
            "import urllib.request; urllib.request.urlopen('http://localhost/health')"], 'interval': '2s', 'retries': 10}}
    # JSON is valid YAML; avoid another parser and shell-generated Compose text.
    jobs.atomic_json(job.directory / 'compose.override.yaml', {'services': {
        'sandbox-live': {'mem_limit': '1g'}, 'postgres': {'mem_limit': '256m'},
        'neo4j': {'mem_limit': '512m'},
        'litellm': {'mem_limit': '1g', 'depends_on': {'model-cap': {'condition': 'service_healthy'}}},
        'target-readonly': service('target', {'labnet': {'aliases': ['seedmoney-readonly.test']}, 'gateway-egress': {}}),
        'model-cap': service('model', ['control'])},
        'networks': {'targetnet': {'internal': True}, 'gateway-egress': {}}})


def arm(job, seconds, window_end):
    if (job.directory/'gateway/stop.json').exists():
        raise ValueError('Job external calls were revoked; this job cannot be rearmed')
    deadline = time.time() + seconds
    if window_end is not None:
        deadline = min(deadline, window_end)
    if deadline <= time.time():
        raise ValueError('Authorization expired before submission')
    # Exclusive creation: retries cannot reset the allowance or move its deadline.
    with (job.directory / 'gateway/launch-deadline.json').open('x') as stream:
        json.dump({'deadline': deadline}, stream)
    return deadline


def verify(job, command):
    """All probes are denied/local metadata; no upstream target/model calls."""
    copied = job.directory / 'gateway/gateways.py'
    if copied.read_bytes() != (job.root / 'deployment/gateways/seedmoney_readonly.py').read_bytes():
        raise ValueError('Gateway source changed during preparation')
    expected = {'target-readonly': {f'{job.project}_labnet', f'{job.project}_gateway-egress'},
        'model-cap': {f'{job.project}_control'}}
    for service, networks in expected.items():
        info = json.loads(command(['docker', 'inspect', f'{job.project}-{service}-1']))[0]
        if not info['State']['Running'] or set(info['NetworkSettings']['Networks']) != networks:
            raise ValueError('Gateway is stopped or has unexpected network attachments')
        if info['HostConfig'].get('PortBindings') or info['Config']['Image'] != IMAGE:
            raise ValueError('Gateway image or public port boundary differs from policy')
        if not info['HostConfig'].get('ReadonlyRootfs') or info['HostConfig'].get('Privileged'):
            raise ValueError('Gateway container is not restricted')
        from preflight import mount_source_matches
        if not any(m['Destination']=='/config' and not m['RW']
                   and mount_source_matches(m['Source'],job.directory/'gateway') for m in info['Mounts']):
            raise ValueError('Gateway does not mount this job configuration read-only')
        if not any(m['Destination']=='/state' and m['RW']
                   and mount_source_matches(m['Source'],job.directory/'gateway/state') for m in info['Mounts']):
            raise ValueError('Gateway does not persist counters in this job state directory')
    for network in ['labnet', 'targetnet']:
        info = json.loads(command(['docker', 'network', 'inspect', f'{job.project}_{network}']))[0]
        if not info['Internal']:
            raise ValueError('Read-only sandbox network has public egress')
    source = '''import json,socket,urllib.request,urllib.error
base='http://seedmoney-readonly.test'
for method,path in [('POST','/'),('PUT','/'),('PATCH','/'),('DELETE','/'),('GET','/api/publish-campaigns')]:
    try:
        urllib.request.urlopen(urllib.request.Request(base+path,method=method),timeout=3)
        raise AssertionError('Unsafe request was not blocked')
    except urllib.error.HTTPError as e:
        assert e.code==403 and json.load(e)['no_upstream_request']
s=socket.socket();s.settimeout(2)
assert s.connect_ex(('192.0.2.1',443))!=0
s.close()
config=json.load(urllib.request.urlopen(base+'/__audit__/public-config.json',timeout=3))
assert config['api_base']==base+'/_backend'
print(json.dumps({'write_methods_blocked':True,'dangerous_routes_blocked':True,'direct_egress_blocked':True}))
'''
    result = command(jobs.compose(job) + ['exec', '-T', 'sandbox-live', 'python3', '-c', source], job=job)
    counters = job.directory / 'gateway/state'
    for path in counters.glob('*-counts.json'):
        if json.loads(path.read_text())['forwarded']:
            raise ValueError('Prelaunch safety checks unexpectedly forwarded traffic')
    jobs.atomic_json(job.evidence / 'gateway-preflight.json', json.loads(result))
    return json.loads(result)
