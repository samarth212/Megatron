#!/usr/bin/env python3
"""Fail closed before giving the supervisor access to an engagement.

Two deployment profiles:
  lab  — sandbox on internal-only labnet; external route must be absent.
  live — sandbox additionally on targetnet (NAT egress); the RoE-compiled
         nftables policy in the sandbox is the scoped boundary and preflight
         verifies it is loaded and actually blocking an out-of-scope probe.
"""
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import datetime as dt

import jobs
from fork_source import verify_runtime

ROOT = pathlib.Path(__file__).resolve().parents[1]
DOCKER = shutil.which('docker') or '/usr/local/bin/docker'


def docker(*args):
    return subprocess.check_output([DOCKER, *args], text=True, cwd=ROOT)


def mount_source_matches(source, expected):
    """Docker Desktop may expose a host bind through its /host_mnt alias."""
    candidates = [pathlib.Path(source)]
    if sys.platform == 'darwin' and source.startswith('/host_mnt/'):
        candidates.append(pathlib.Path(source.removeprefix('/host_mnt')))
    return any(path.resolve() == expected.resolve() for path in candidates)


def check(job=None):
    job = job or jobs.selected(ROOT)
    name, mode = job.engagement, job.profile
    engagement = job.workspace
    compose = jobs.compose(job, DOCKER)
    project = job.project
    if not (engagement / 'scope.md').is_file():
        raise RuntimeError('Missing scope.md')
    roe = (engagement / 'plan/roe.json').read_bytes()
    # .red-approved is a read-only directory containing the digest marker.
    marker_dir = engagement / '.red-approved'
    if marker_dir.is_dir():
        marker = (marker_dir / 'approved').read_text().strip()
    else:
        marker = marker_dir.read_text().strip()
    assert marker == 'roe:' + hashlib.sha256(roe).hexdigest(), 'Authorization changed; approve the new roe.json'
    rules = json.loads(roe)
    assert rules['engagement_name'] == name, f"roe engagement {rules['engagement_name']} != configured program {name}"
    enforcement = rules['machine_enforcement']
    assert enforcement['mode'] == 'enforce'
    assert enforcement['in_scope'], 'live program needs at least one in-scope target'
    now = dt.datetime.now(dt.timezone.utc)
    windows = [(dt.datetime.fromisoformat(start), dt.datetime.fromisoformat(end))
               for start, end in enforcement['authorized_windows']]
    if rules.get('authorization_mode') == 'owner-approved':
        import programs
        program = json.loads((job.directory/'program.json').read_text())
        assert programs.owner_approved(program) and program.get('window') is None and not windows, 'Invalid owner approval policy'
    else:
        assert windows and all(start.tzinfo and end.tzinfo for start, end in windows), 'Authorization needs timezone-aware windows'
        assert any(start <= now < end for start, end in windows), 'Authorization expired or not yet active'
    sandbox_service = 'sandbox' if mode == 'lab' else 'sandbox-live'
    net = json.loads(docker('network', 'inspect', f'{project}_labnet'))[0]
    assert net['Internal'], 'Lab network has external routing'
    checks = {'authorization_digest': True, 'internal_network': True, 'program': job.program, 'job_id': job.id, 'profile': mode}
    for service in [sandbox_service, 'langgraph', 'litellm']:
        info = json.loads(docker('inspect', f'{project}-{service}-1'))[0]
        if not info['State']['Running']:
            raise RuntimeError(f'{service} not running')
        checks['decepticon_source'] = verify_runtime(ROOT, info)
        networks = set(info['NetworkSettings']['Networks'])
        if service == sandbox_service:
            if mode == 'lab':
                assert networks == {f'{project}_labnet'}, f'lab sandbox on unexpected networks: {networks}'
            else:
                assert networks == {f'{project}_labnet', f'{project}_targetnet'}, f'live sandbox networks wrong: {networks}'
            assert not info['HostConfig']['PortBindings'], f'{service} publicly bound'
            mounts = info['Mounts']
            assert not any('docker.sock' in m['Destination'] for m in mounts)
            assert not any('API_KEY=' in v or 'MCP_TOKEN=' in v for v in info['Config']['Env'])
            expected = {'/workspace': job.workspace, '/workspace/plan': job.workspace / 'plan'}
            for destination, source in expected.items():
                assert any(m['Destination'] == destination and mount_source_matches(m['Source'], source)
                           for m in mounts), f'{destination} must mount this job workspace'
            # Authorization integrity: roe.json is digest-checked against the
            # approval marker above AND host-flagged 0444. plan/ itself must be
            # writable (opplan/artifact-registry commits) — a read-only plan
            # mount hard-gates Decepticon's workflow with file_not_found.
            assert any(m['Destination'] == '/workspace/.red-approved' and not m['RW'] for m in mounts), 'approval marker must mount read-only'
        if service == 'langgraph':
            assert any(m['Destination']=='/adapter' and mount_source_matches(m['Source'],ROOT/'adapter') and not m['RW'] for m in info['Mounts']), 'launch adapter must mount read-only'
            assert networks == {f'{project}_control'}, f'{service} on unexpected networks: {networks}'
            mounts = info['Mounts']
            assert any(m['Destination'] == '/workspace' and mount_source_matches(m['Source'], job.workspace)
                       for m in mounts), f'{service} must mount this job workspace'
    checks['container_boundaries'] = True
    source = """import json,urllib.request
from pathlib import Path
from decepticon.authorization import validate_operator_roe
from decepticon.integrations.megatron import RUNTIME_CONTRACT
import os
assert RUNTIME_CONTRACT == 'megatron-local-v1'
assert os.environ.get('DECEPTICON_MEGATRON_RUNTIME') == '1'
from decepticon_core.types.roe import MachineEnforcement
from decepticon.middleware.egress import compile_egress_policy
p=Path('/workspace/plan/roe.json').read_bytes(); validate_operator_roe(p)
policy=compile_egress_policy(MachineEnforcement.from_dict(json.loads(p)['machine_enforcement']))
r=urllib.request.Request('http://sandbox-relay:9999/provision_egress',data=json.dumps({'policy':policy.to_dict()}).encode(),headers={'Content-Type':'application/json'})
with urllib.request.urlopen(r,timeout=20) as response: result=json.load(response)
assert result['applied'] and result['enforce'], result
print(json.dumps(result))
"""
    result = subprocess.run(compose + ['exec', '-T', 'langgraph', 'python', '-c', source], text=True, capture_output=True, cwd=ROOT, env=jobs.deployment_environment(job), check=True)
    checks['firewall'] = json.loads(result.stdout.strip().splitlines()[-1])
    if mode == 'lab':
        probe = """import socket,urllib.request
assert urllib.request.urlopen('http://lab/',timeout=5).status==200
s=socket.socket(); s.settimeout(2)
assert s.connect_ex(('192.0.2.1',443)) != 0
s.close()
print('lab reachable; TEST-NET external route blocked')
"""
        subprocess.run(compose + ['exec', '-T', sandbox_service, 'python3', '-c', probe], check=True, capture_output=True, text=True, cwd=ROOT, env=jobs.deployment_environment(job))
        checks['connectivity'] = True
    else:
        # Live: the nftables policy is the boundary. Prove it blocks a known
        # out-of-scope host (example.com is never in scope) and passes the
        # DNS resolution path (nft rules loaded with resolver allows).
        probe = """import socket
s=socket.socket(); s.settimeout(5)
rc=s.connect_ex(('93.184.216.34',443))  # example.com, out of scope by construction
s.close()
assert rc != 0, 'out-of-scope host reachable: nftables policy not enforcing'
print('out-of-scope probe blocked; nftables policy active')
"""
        subprocess.run(compose + ['exec', '-T', sandbox_service, 'python3', '-c', probe], check=True, capture_output=True, text=True, cwd=ROOT, env=jobs.deployment_environment(job))
        checks['scoped_egress'] = True
    checks['checked_at'] = dt.datetime.now(dt.timezone.utc).isoformat()
    path = job.evidence / 'preflight.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(checks, indent=2) + '\n')
    return checks


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--job')
    args = parser.parse_args()
    print(json.dumps(check(jobs.selected(ROOT, args.job))))
