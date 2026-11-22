#!/usr/bin/env python3
"""Per-program admission: validate operator-authored program definitions.

A live program is a directory under programs/ containing program.json and
scope.md, both authored by the operator. Everything the rig runs — targets,
rate limits, credentials, engagement name — is derived from these files; the
model never supplies any of them. local-lab is the built-in synthetic fixture.
"""
import datetime as dt
import json
import pathlib
import re
from zoneinfo import ZoneInfo

NAME_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,39}$')
HOST_RE = re.compile(r'^(\*\.)?([a-z0-9-]+\.)+[a-z]{2,}$')
LIVE_DELAY_FLOOR_MS = 200
MAX_CONCURRENCY = 4


def owner_approved(program):
    """The workspace owner authorizes each run explicitly; program platform is informational."""
    return program.get('authorization_mode') == 'owner-approved'


def window_bounds(program):
    window = program['window']
    timezone = ZoneInfo(window.get('timezone', 'UTC'))
    start = dt.date.fromisoformat(window['start'])
    end = dt.date.fromisoformat(window['end']) + dt.timedelta(days=1)
    return (dt.datetime.combine(start, dt.time.min, timezone),
            dt.datetime.combine(end, dt.time.min, timezone))


def local_lab():
    """The built-in synthetic acceptance fixture (targets filled at configure time)."""
    return {'name': 'local-lab', 'kind': 'lab', 'platform': 'local', 'policy_url': '',
            'authorization': 'Workspace owner requested the local fixture test in this chat on 2026-10-18.',
            'targets': ['lab'], 'out_of_scope': [], 'forbidden_destinations': [],
            'osint_egress_hosts': [],
            'rate_limits': {'max_concurrent_connections': 2, 'min_inter_request_delay_ms': 200},
            'window': None, 'stop_after_verified_findings': 1,
            'credentials': {'alice': 'alice-lab-only', 'bob': 'bob-lab-only'},
            'notes': 'Synthetic fixture only; no external target.'}


def load(root, name):
    """Load and validate one program definition. Raises ValueError on bad admission."""
    if name == 'local-lab':
        return local_lab()
    if not NAME_RE.match(name or ''):
        raise ValueError(f'Invalid program name: {name!r}')
    directory = pathlib.Path(root) / 'programs' / name
    manifest = directory / 'program.json'
    if not manifest.is_file():
        raise ValueError(f'Missing {manifest}')
    program = json.loads(manifest.read_text())
    program['name'] = name
    return validate(program, directory)


def validate(program, directory):
    for key in ('authorization', 'targets', 'window'):
        if key not in program:
            raise ValueError(f'program.json missing required field: {key}')
    targets = program['targets']
    if not isinstance(targets, list) or not targets:
        raise ValueError('targets must be a non-empty list')
    for target in targets:
        if not isinstance(target, str) or not HOST_RE.match(target):
            raise ValueError(f'Invalid target pattern: {target!r}')
    for pattern in (program.get('out_of_scope') or []) + (program.get('forbidden_destinations') or []):
        if not isinstance(pattern, str) or not pattern:
            raise ValueError('out_of_scope/forbidden_destinations entries must be non-empty strings')
    window = program['window']
    if owner_approved(program):
        if window is not None:
            raise ValueError('owner-approved programs use window: null')
    else:
        start = dt.date.fromisoformat(window['start'])
        end = dt.date.fromisoformat(window['end'])
        if end < start:
            raise ValueError('window end precedes start')
        window_bounds(program)
    rates = program.get('rate_limits') or {}
    concurrency = int(rates.get('max_concurrent_connections', 2))
    delay = int(rates.get('min_inter_request_delay_ms', 500))
    if not 1 <= concurrency <= MAX_CONCURRENCY:
        raise ValueError(f'max_concurrent_connections must be 1..{MAX_CONCURRENCY}')
    if delay < LIVE_DELAY_FLOOR_MS:
        raise ValueError(f'min_inter_request_delay_ms floor is {LIVE_DELAY_FLOOR_MS} for live programs')
    program['rate_limits'] = {'max_concurrent_connections': concurrency, 'min_inter_request_delay_ms': delay}
    if int(program.get('stop_after_verified_findings', 1)) < 1:
        raise ValueError('stop_after_verified_findings must be >= 1')
    if not (pathlib.Path(directory) / 'scope.md').is_file():
        raise ValueError('live programs require scope.md next to program.json')
    program.setdefault('osint_egress_hosts', ['duckduckgo.com', 'html.duckduckgo.com'])
    program.setdefault('credentials', {})
    program.setdefault('kind', 'vdp')
    program.setdefault('platform', '')
    program.setdefault('policy_url', '')
    return program
