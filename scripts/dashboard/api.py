"""Small same-origin API for the React operator console."""
import re
from .catalog import DashboardError, catalog
from .history import JobViews
from .progress import ACTIVE, NOT_STARTED, TERMINAL
from .launches import Launches
from .reports import document, reports, proof
from .reviews import decide, history


class DashboardAPI:
    def __init__(self, root, workflow, stop, spawn=None):
        self.root, self.workflow, self.stop = root, workflow, stop
        self.jobs = JobViews(root, workflow)
        self.launches = Launches(root, spawn)

    def dispatch(self, method, path, payload=None):
        if method == 'GET' and path == '/api/dashboard/catalog': return 200, {'targets': catalog(self.root)}
        if method == 'GET' and path == '/api/dashboard/jobs': return 200, {'jobs': self.jobs.history()}
        if method == 'GET' and path == '/api/dashboard/launches': return 200, {'launches': self.launches.history()}
        if method == 'POST' and path == '/api/dashboard/launches': return 202, self.launches.start(payload)
        match = re.fullmatch(r'/api/dashboard/launches/([a-z0-9-]+)', path)
        if method == 'GET' and match: return 200, self.launches.view(match[1])
        evidence = re.fullmatch(r'/api/dashboard/jobs/([a-z0-9-]+)/documents/([^/]+)/proof/([a-f0-9]{64})',path)
        if method == 'GET' and evidence:
            return 200, proof(self.jobs.job(evidence[1]),evidence[2],evidence[3])
        match = re.fullmatch(r'/api/dashboard/jobs/([a-z0-9-]+)(?:/(reports|reviews|stop|documents/[^/]+))?', path)
        if not match: raise DashboardError('NOT_FOUND', 'Endpoint not found.', 404)
        job = self.jobs.job(match[1]); operation = match[2]
        if method == 'GET':
            if operation is None: return 200, self.jobs.detail(job.id)
            if operation == 'reports': return 200, reports(job)
            if operation == 'reviews': return 200, {'reviews': history(job)}
            if operation and operation.startswith('documents/'):
                return 200, document(job, operation.split('/', 1)[1])
        if method == 'POST':
            if operation == 'reviews': return 201, decide(job, payload, self.workflow(job))
            if operation == 'stop':
                expected = {'job_id':job.id,'workflow_id':'megatron-launch-'+job.id}
                if payload != expected:
                    raise DashboardError('STOP_IDENTITY_MISMATCH', 'Selection changed. Confirm Stop for this exact job.',409)
                self.jobs.invalidate(job.id)
                state = self.workflow(job)
                if state.get('job_id',job.id) != job.id or state.get('workflow_id',expected['workflow_id']) != expected['workflow_id']:
                    raise DashboardError('STOP_IDENTITY_MISMATCH','Workflow status belongs to another run. Nothing was stopped.',409)
                phase = state.get('phase','unavailable')
                if phase in NOT_STARTED:
                    raise DashboardError('JOB_NOT_STARTED','This job has never started. Nothing was stopped.',409)
                if phase in TERMINAL:
                    return 200, {**expected,'status':'already_finished'}
                if phase not in ACTIVE:
                    raise DashboardError('STOP_UNCONFIRMED','Live job status is unavailable. No stop was confirmed.',503)
                code, result = self.stop(job)
                self.jobs.invalidate(job.id)
                if code != 200:
                    raise DashboardError('STOP_UNCONFIRMED', 'Could not request a stop. Inspect job diagnostics.',503)
                if isinstance(result.get('output'),str):
                    import json
                    try: result = json.loads(result['output'])
                    except ValueError: result = {}
                if result.get('job_id') != job.id or result.get('status') not in {'stop_requested','already_finished'}:
                    raise DashboardError('STOP_UNCONFIRMED','The stop response did not confirm this job. Check its status.',503)
                return (202 if result['status']=='stop_requested' else 200), {**expected,'status':result['status']}
        raise DashboardError('METHOD_NOT_ALLOWED', 'Method not allowed.', 405)
