"""Display only registry-owned artifacts, pinned to their saved content."""
import hashlib
from .catalog import DashboardError
from .storage import read_json, read_owned


def registry(job):
    value = read_json(job.workspace, 'plan/artifact-registry.json', {})
    return value.get('artifacts', {})


def snapshot(job, identifier):
    artifact = registry(job).get(identifier)
    if not artifact or not artifact.get('revisions'):
        raise DashboardError('REPORT_NOT_FOUND', 'The report is not ready yet.', 404)
    revision = artifact['revisions'][-1]
    if artifact['draft'] != revision['draft']:
        raise DashboardError('REPORT_CHANGING', 'This document is still being edited. Try again shortly.', 409)
    content = read_owned(job.workspace, revision['relative_path'])
    digest = hashlib.sha256(content.encode()).hexdigest()
    if digest != revision['markdown_sha256']:
        raise DashboardError('REPORT_CHANGED', 'Saved document differs from its registered revision.', 409)
    return artifact, revision, digest


def reports(job):
    artifacts = registry(job)
    summaries = []
    for identifier, artifact in artifacts.items():
        if artifact['draft']['kind'] != 'finding' or not artifact.get('revisions'): continue
        latest = artifact['revisions'][-1]; draft = latest['draft']; metadata = draft.get('metadata', {})
        summaries.append({'id': identifier, 'label': artifact['label'], 'title': draft['title'],
            'severity': draft.get('severity'), 'verification': metadata.get('verification_status', 'unverified'),
            'report_status': metadata.get('report_status', 'draft'), 'revision': latest['revision'],
            'caveats': metadata.get('verification_rationale', ''), 'cvss': metadata.get('cvss_score')})
    candidates = [(key, a) for key, a in artifacts.items() if a['draft']['kind'] == 'assessment_report' and a.get('revisions')]
    if len(candidates) != 1:
        return {'report': None, 'findings': summaries}
    identifier, _ = candidates[0]
    artifact, revision, digest = snapshot(job, identifier)
    return {'findings': summaries, 'report': {'id': identifier, 'revision': revision['revision'],
        'sha256': digest, 'title': artifact['draft']['title'], 'body': artifact['draft']['body'],
        'filename': 'security-assessment-report.md'}}


def document(job, identifier):
    artifact, revision, digest = snapshot(job, identifier)
    if artifact['draft']['kind'] not in {'finding', 'assessment_report', 'info_entry'}:
        raise DashboardError('DOCUMENT_NOT_FOUND', 'Document not available.', 404)
    return {'id': identifier, 'title': artifact['draft']['title'], 'body': artifact['draft']['body'],
        'revision': revision['revision'], 'sha256': digest}
