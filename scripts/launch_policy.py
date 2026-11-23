"""Validate operator launch profiles without starting services or spending tokens."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import re

import programs


class LaunchError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


GATEWAY_TARGETS = {
    'seedmoney-readonly': (['seedmoney-readonly.test'], True),
    'google-readonly': (['google-readonly.test'], False),
    'muse-readonly': (['muse-readonly.test'], False),
    'hackthebox-readonly': (['hackthebox-readonly.test'], False),
    'vinted-readonly': (['vinted-readonly.test'], False),
    'bunq-readonly': (['bunq-readonly.test'], False),
    'idenfy-readonly': (['idenfy-readonly.test'], False),
}

# Per-gateway ceilings: SeedMoney reads live donor data, so its caps stay
# privacy-tight; the anonymous Google and Meta Muse profiles permit
# research-scale budgets.
GATEWAY_CEILINGS = {
    'seedmoney-readonly': {'max_model_calls': 50, 'max_target_requests': 80, 'max_donor_reads': 3, 'max_seconds': 2700},
    'google-readonly': {'max_model_calls': 400, 'max_target_requests': 600, 'max_donor_reads': 3, 'max_seconds': 14400},
    'muse-readonly': {'max_model_calls': 400, 'max_target_requests': 600, 'max_donor_reads': 3, 'max_seconds': 14400},
    'hackthebox-readonly': {'max_model_calls': 400, 'max_target_requests': 600, 'max_donor_reads': 3, 'max_seconds': 14400},
    'vinted-readonly': {'max_model_calls': 400, 'max_target_requests': 600, 'max_donor_reads': 3, 'max_seconds': 14400},
    'bunq-readonly': {'max_model_calls': 400, 'max_target_requests': 600, 'max_donor_reads': 3, 'max_seconds': 14400},
    'idenfy-readonly': {'max_model_calls': 400, 'max_target_requests': 600, 'max_donor_reads': 3, 'max_seconds': 14400},
}


def validate(root, program_name, model=None):
    program = programs.load(root, program_name)
    if program['kind'] == 'lab':
        raise LaunchError('PROFILE_UNSUPPORTED', 'This launcher currently supports bounded live read-only profiles; use make run for the lab')
    now = dt.datetime.now(dt.timezone.utc)
    owner = programs.owner_approved(program)
    start, end = (None, None) if owner else programs.window_bounds(program)
    if not owner and not start <= now < end:
        raise LaunchError('AUTHORIZATION_WINDOW', 'Program testing window is inactive. Update programs/' + program_name + '/program.json only with operator authorization; dates are never extended automatically')
    profile = json.loads((root / '.local/launch-profiles' / (program_name + '.json')).read_text())
    gateway = profile.get('gateway')
    if gateway not in GATEWAY_TARGETS:
        raise LaunchError('PROFILE_UNSUPPORTED', 'A matching supported read-only gateway profile is required')
    targets, seeded_key = GATEWAY_TARGETS[gateway]
    if program['targets'] != targets:
        raise LaunchError('PROFILE_UNSUPPORTED', 'Program targets must match the gateway profile exactly')
    if program['rate_limits']['max_concurrent_connections'] != 1 or program['rate_limits']['min_inter_request_delay_ms'] < 1000:
        raise LaunchError('RATE_POLICY', 'Read-only gateway requires one concurrent request and at least 1000ms pacing')
    if program.get('osint_egress_hosts') or program.get('credentials'):
        raise LaunchError('SCOPE_POLICY', 'This gateway profile forbids OSINT egress and user credentials')
    limits = profile['limits']
    ceilings = GATEWAY_CEILINGS[gateway]
    for key, ceiling in ceilings.items():
        if type(limits.get(key)) is not int or not 1 <= limits[key] <= ceiling:
            raise LaunchError('LIMIT_POLICY', f'{key} must be a positive integer no greater than {ceiling}; edit approved policy explicitly for larger limits')
    if not (type(limits.get('poll_seconds')) is int and type(limits.get('stall_seconds')) is int
            and 1 <= limits['poll_seconds'] <= 60 and limits['poll_seconds'] <= limits['stall_seconds'] <= limits['max_seconds']):
        raise LaunchError('LIMIT_POLICY', 'Require 1 <= poll <= 60 and poll <= stall <= max seconds')
    if model and model != profile['model']:
        raise LaunchError('MODEL_MISMATCH', 'Requested model differs from the operator launch profile')
    if not re.fullmatch(r'[a-zA-Z0-9._/-]+', profile['model']):
        raise LaunchError('MODEL_INVALID', 'Invalid model identifier')
    if seeded_key:
        if not isinstance(profile.get('public_key'), str) or not re.fullmatch(r'sb_publishable_[A-Za-z0-9_-]+', profile['public_key']):
            raise LaunchError('PUBLIC_CONFIG', 'SeedMoney profile requires the deployed sb_publishable_ browser key; privileged keys are forbidden')
    elif profile.get('public_key'):
        raise LaunchError('PUBLIC_CONFIG', 'The anonymous Google profile must not configure any credential')
    provider_path = Path(profile['provider_file']).expanduser()
    if not provider_path.is_absolute():
        provider_path = root / provider_path
    provider = json.loads(provider_path.read_text())
    from urllib.parse import urlsplit
    origin = urlsplit(provider['base_url'])
    if origin.scheme != 'https' or not origin.hostname or origin.username or origin.password:
        raise LaunchError('PROVIDER_CONFIG', 'Provider base_url must be an HTTPS URL without embedded credentials')
    if not isinstance(provider.get('api_key'), str) or not provider['api_key']:
        raise LaunchError('PROVIDER_CONFIG', 'Provider configuration lacks an API key')
    provider = {**provider, 'model': profile['model']}
    scope = (root / 'programs' / program_name / 'scope.md').read_bytes()
    fingerprint = hashlib.sha256(json.dumps([program, profile, provider], sort_keys=True).encode() + scope).hexdigest()
    return {'program': program, 'profile': profile, 'provider': provider, 'window_end': end.timestamp() if end else None,
        'fingerprint': fingerprint, 'scope_sha256': hashlib.sha256(scope).hexdigest()}


def validate_snapshot(job, settings, *, gateway=False):
    """Check the compiled job, not just source files that can change during setup."""
    import configure
    expected = configure.build_roe(settings['program'], dt.datetime.now(dt.timezone.utc))
    expected['engagement_name'] = job.engagement
    if (json.loads((job.directory/'program.json').read_text()) != settings['program']
            or hashlib.sha256((job.workspace/'scope.md').read_bytes()).hexdigest() != settings['scope_sha256']
            or json.loads((job.workspace/'plan/roe.json').read_text()) != expected):
        raise LaunchError('POLICY_CHANGED', 'Compiled job scope differs from the approved launch snapshot; no submission attempted')
    if gateway:
        import jobs
        expected_config = {**settings['profile']['limits'], 'gateway': settings['profile']['gateway'],
            'public_key': settings['profile']['public_key'],
            'provider_base': settings['provider']['base_url'], 'model': settings['provider']['model'],
            'min_inter_request_delay_ms': settings['program']['rate_limits']['min_inter_request_delay_ms']}
        environment = jobs.deployment_environment(job)
        expected_environment = {'CUSTOM_OPENAI_API_BASE': 'http://model-cap/v1',
            'CUSTOM_OPENAI_API_KEY': settings['provider']['api_key'],
            'CUSTOM_OPENAI_MODEL': settings['provider']['model'],
            'DECEPTICON_MODEL': 'custom/' + settings['provider']['model']}
        if (json.loads((job.directory/'gateway/config.json').read_text()) != expected_config
                or any(environment.get(key) != value for key,value in expected_environment.items())):
            raise LaunchError('POLICY_CHANGED', 'Compiled gateway limits or provider routing differ from the approved snapshot')

