"""Trusted target catalog. Browser input cannot add a target or change its scope."""
from launch_policy import validate

TARGETS = {
    'seedmoney': {'id': 'seedmoney', 'name': 'SeedMoney', 'program': 'seedmoney-readonly',
        'description': 'Read-only investigation of the approved SeedMoney scope.'},
    'google-vrp': {'id': 'google-vrp', 'name': 'Google VRP', 'program': 'google-vrp',
        'description': 'Anonymous bounded read-only testing of Google VRP in-scope domains.'},
    'meta-muse': {'id': 'meta-muse', 'name': 'Meta Muse', 'program': 'meta-muse',
        'description': 'Anonymous bounded read-only recon of Meta Muse public web surfaces.'},
    'hackthebox': {'id': 'hackthebox', 'name': 'Hack The Box', 'program': 'hackthebox-vdp',
        'description': 'Read-only recon of HTB application subdomains (VDP).'},
    'vinted': {'id': 'vinted', 'name': 'Vinted', 'program': 'vinted-mbb',
        'description': 'Read-only recon of Vinted marketplace surfaces (Bug Bounty).'},
    'bunq': {'id': 'bunq', 'name': 'bunq', 'program': 'bunq-rd',
        'description': 'Read-only recon of bunq web app surfaces (Responsible Disclosure).'},
    'idenfy': {'id': 'idenfy', 'name': 'iDenfy', 'program': 'idenfy-rd',
        'description': 'Read-only recon of iDenfy KYC public surfaces (Responsible Disclosure).'},
}


class DashboardError(ValueError):
    def __init__(self, code, message, status=400):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


def target(identifier):
    if not isinstance(identifier, str) or identifier not in TARGETS:
        raise DashboardError('UNKNOWN_TARGET', 'Choose a configured target.')
    return TARGETS[identifier]


def catalog(root):
    rows = []
    for item in TARGETS.values():
        row = {**item, 'available': False}
        try:
            settings = validate(root, item['program'])
            row.update(available=True, model=settings['profile']['model'],
                limits=settings['profile']['limits'], policy=settings['fingerprint'],
                scope=(root/'programs'/item['program']/'scope.md').read_text()[:20000])
        except Exception:
            row['reason'] = 'Local scope, provider, or launch settings need attention. See docs/launcher.md.'
        rows.append(row)
    return rows
