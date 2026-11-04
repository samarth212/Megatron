"""Local human decisions tied to exact assessment bytes. Never submits a report."""
import datetime as dt
import uuid
import jobs
from .catalog import DashboardError
from .reports import reports
from .storage import read_json

DECISIONS = {'approved', 'changes_requested', 'rejected'}


def history(job):
    directory = job.directory/'reviews'
    rows = []
    for path in directory.glob('*.json'):
        value = read_json(directory, path.name)
        if isinstance(value, dict): rows.append(value)
    return sorted(rows, key=lambda v: v['at'], reverse=True)


def decide(job, payload, workflow):
    if set(payload) != {'decision', 'notes', 'report_id', 'revision', 'sha256'}:
        raise DashboardError('INVALID_REVIEW', 'Review the current report before saving a decision.')
    if not isinstance(payload['decision'], str) or payload['decision'] not in DECISIONS or not isinstance(payload['notes'], str) or len(payload['notes']) > 4000:
        raise DashboardError('INVALID_REVIEW', 'Choose a decision and keep notes under 4,000 characters.')
    if type(payload['revision']) is not int or payload['revision'] < 1 or not isinstance(payload['sha256'], str) or not isinstance(payload['report_id'], str):
        raise DashboardError('INVALID_REVIEW', 'Review must identify the exact report revision.')
    if payload['decision'] != 'approved' and not payload['notes'].strip():
        raise DashboardError('NOTES_REQUIRED', 'Add a short reason for this decision.')
    if workflow.get('phase') not in {'ready_for_review', 'completed_scope'}:
        raise DashboardError('NOT_READY_FOR_REVIEW', 'Wait for native finalization before reviewing.', 409)
    with jobs.lock(job, 'human-review'):
        current = reports(job)['report']
        if not current or any(payload[key] != current[field] for key, field in
                [('report_id', 'id'), ('revision', 'revision'), ('sha256', 'sha256')]):
            raise DashboardError('STALE_REVIEW', 'The report changed. Reload it before deciding.', 409)
        record = {'id': str(uuid.uuid4()), 'at': dt.datetime.now(dt.timezone.utc).isoformat(),
            'job_id': job.id, **payload, 'actor': 'local-operator'}
        previous = history(job)
        if previous and all(previous[0].get(k) == record[k] for k in payload):
            return previous[0]
        jobs.atomic_json(job.directory/'reviews'/(record['id']+'.json'), record)
        return record
