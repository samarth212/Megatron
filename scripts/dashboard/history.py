"""Job discovery never adopts a different target or consults a global active job."""
import time
import threading
import jobs
from .catalog import DashboardError, TARGETS
from .storage import read_json
from .progress import progress, NOT_STARTED


class JobViews:
    def __init__(self, root, workflow):
        self.root, self.workflow = root, workflow
        self.lock = threading.Lock()
        self.cache = {}
        self.query_locks = {}
        self.versions = {}

    def job(self, identifier):
        try:
            job = jobs.load(self.root, identifier)
        except (ValueError, OSError, KeyError):
            raise DashboardError('JOB_NOT_FOUND', 'This job is not available.', 404) from None
        if job.program not in {v['program'] for v in TARGETS.values()}:
            raise DashboardError('JOB_NOT_FOUND', 'This job is not available.', 404)
        return job

    def history(self):
        directory = self.root/'.local/jobs'
        result = []
        for path in directory.iterdir() if directory.is_dir() else []:
            try:
                job = self.job(path.name)
                manifest = read_json(job.directory, 'job.json', {})
                cached = read_json(self.root/'.local/dashboard/status', job.id+'.json', {})
                target = next((key for key, value in TARGETS.items() if value['program'] == job.program), job.program)
                result.append({'id': job.id, 'target': target, 'created_at': manifest.get('created_at'),
                    'temporal_status': ('Not started' if cached.get('phase') in NOT_STARTED else cached.get('temporal_status', 'Status not checked')),
                    'step': cached.get('step'), 'phase': cached.get('phase')})
            except DashboardError:
                continue
        return sorted(result, key=lambda r: r.get('created_at') or '', reverse=True)[:100]

    def invalidate(self, identifier):
        with self.lock:
            self.versions[identifier] = self.versions.get(identifier,0)+1
            self.cache.pop(identifier,None)

    def detail(self, identifier):
        job = self.job(identifier)
        with self.lock:
            query_lock = self.query_locks.setdefault(identifier, threading.Lock())
        with query_lock:
            with self.lock:
                version = self.versions.get(identifier,0)
                cached = self.cache.get(identifier)
            if cached and time.monotonic()-cached[0] < 3:
                workflow = cached[1]
            else:
                workflow = self.workflow(job)
                with self.lock:
                    if version == self.versions.get(identifier,0):
                        self.cache[identifier] = (time.monotonic(), workflow)
        if workflow.get('job_id',job.id) != job.id or workflow.get('workflow_id','megatron-launch-'+job.id) != 'megatron-launch-'+job.id:
            workflow = {'phase':'unavailable'}
        view = {'id': job.id, 'target': 'seedmoney',
            'created_at': read_json(job.directory, 'job.json', {}).get('created_at'),
            **progress(job, workflow),
            'diagnostics': {'job_id': job.id, 'workflow_id': 'megatron-launch-'+job.id,
                'phase': workflow.get('phase', 'unavailable')}}
        with self.lock:
            if view['phase'] != 'unavailable' and version == self.versions.get(identifier,0):
                jobs.atomic_json(self.root/'.local/dashboard/status'/f'{job.id}.json', {
                k: view[k] for k in ['step', 'phase', 'temporal_status']})
        return view
