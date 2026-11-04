"""Display only registry-owned artifacts, pinned to their saved content."""
import hashlib
import json
from .catalog import DashboardError
from .storage import read_owned


def registry(job):
    path = job.workspace/'plan/artifact-registry.json'
    if not path.exists(): return {}
    try:
        value = json.loads(read_owned(job.workspace, 'plan/artifact-registry.json', 8_000_000))
        if not isinstance(value.get('artifacts'), dict): raise ValueError('invalid registry')
        return value['artifacts']
    except (ValueError, AttributeError):
        raise DashboardError('REGISTRY_INVALID', 'The saved artifact registry needs attention.', 409) from None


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
            'caveats': metadata.get('verification_rationale', '') if isinstance(metadata.get('verification_rationale', ''), str) else '', 'cvss': metadata.get('cvss_score')})
    candidates = [(key, a) for key, a in artifacts.items() if a['draft']['kind'] == 'assessment_report' and a.get('revisions')]
    if len(candidates) != 1:
        return {'report': None, 'findings': summaries}
    identifier, _ = candidates[0]
    try:
        artifact, revision, digest = snapshot(job, identifier)
    except DashboardError as error:
        return {'report':None,'findings':summaries,'report_error':{'code':error.code,
            'message':'The assessment file is missing or differs from its registered revision. Saved findings remain available; approval is blocked.'}}
    return {'findings': summaries, 'report': {'id': identifier, 'revision': revision['revision'],
        'sha256': digest, 'title': artifact['draft']['title'], 'body': artifact['draft']['body'],
        'filename': 'security-assessment-report.md'}}


def document(job, identifier):
    artifact, revision, digest = snapshot(job, identifier)
    if artifact['draft']['kind'] not in {'finding', 'assessment_report', 'info_entry'}:
        raise DashboardError('DOCUMENT_NOT_FOUND', 'Document not available.', 404)
    return {'id': identifier, 'title': artifact['draft']['title'], 'body': artifact['draft']['body'],
        'revision': revision['revision'], 'sha256': digest, 'evidence':proof_index(job,identifier)}


def proof_index(job, identifier):
    artifact, _, _ = snapshot(job, identifier)
    if artifact['draft']['kind'] != 'finding': return []
    verdicts = [r for r in artifact['revisions'] if r.get('author', {}).get('role')
        in {'finding_verifier', 'verifier', 'validator'}]
    hashes = verdicts[-1]['draft'].get('metadata', {}).get('verified_evidence_hashes', {}) if verdicts else {}
    if not isinstance(hashes, dict): return []
    return [{'id':hashlib.sha256(path.encode()).hexdigest(),'path':path,'sha256':digest}
        for path,digest in hashes.items() if isinstance(path,str) and isinstance(digest,str)
        and path.startswith(('findings/evidence/','evidence/','recon/'))]


def proof(job, identifier, proof_id):
    item = next((item for item in proof_index(job,identifier) if item['id']==proof_id),None)
    if not item: raise DashboardError('PROOF_NOT_FOUND','Saved proof not found.',404)
    content = read_owned(job.workspace,item['path'],256_000)
    if hashlib.sha256(content.encode()).hexdigest()!=item['sha256']:
        raise DashboardError('PROOF_CHANGED','Saved proof differs from the verifier snapshot.',409)
    return {**item,'content':content}
