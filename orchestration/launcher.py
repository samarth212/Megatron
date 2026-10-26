"""Host-local launch transaction. Never blindly retry an ambiguous launch."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from uuid import UUID

# CLI/tests add scripts/ to sys.path, matching existing Megatron entry points.
import jobs
from orchestration.models import LaunchResult, workflow_id

START_SCRIPT = '''import asyncio,json,sys
sys.path.insert(0,'/adapter')
import control
async def launch():
    result = await control.decepticon_start_engagement()
    if not result.get('run_id'):
        latest = await control.client.latest_run(result['thread_id'])
        if not latest or not latest.get('run_id'):
            raise RuntimeError('Existing engagement has no run to adopt')
        result['run_id'] = latest['run_id']
    print(json.dumps({key:result[key] for key in ('engagement_name','thread_id','run_id')}))
asyncio.run(launch())
'''


class LaunchBlocked(RuntimeError):
    pass


class Launcher:
    def __init__(self, root, *, preflight=None, dispatch=None):
        self.root = Path(root)
        self.preflight = preflight or self._preflight
        self.dispatch = dispatch or self._dispatch

    @staticmethod
    def _preflight(job):
        from preflight import check
        check(job)

    @staticmethod
    def _dispatch(job):
        command = jobs.compose(job, shutil.which('docker') or '/usr/local/bin/docker')
        result = subprocess.run(command + ['exec','-T','langgraph','python','-c',START_SCRIPT],
            cwd=job.root, env=jobs.deployment_environment(job),
            capture_output=True, text=True, check=True, timeout=60)
        return json.loads(result.stdout)

    def launch(self, job_id):
        owner = workflow_id(job_id)
        job = jobs.load(self.root, job_id)  # Never read the active-job pointer.
        try:
            with jobs.lock(job, 'controller', blocking=False):
                return self._locked_launch(job, owner)
        except BlockingIOError:
            raise LaunchBlocked('This job already has an active controller') from None

    def _locked_launch(self, job, owner):
        saved = job.supervisor / 'temporal-launch.json'
        digest = hashlib.sha256((job.workspace/'plan/roe.json').read_bytes()).hexdigest()
        if saved.exists():
            record = json.loads(saved.read_text())
            if record.get('job_id') != job.id or record.get('workflow_id') != owner or record.get('scope_digest') != digest:
                raise LaunchBlocked('Saved launch identity or scope does not match this job')
            if record.get('phase') != 'started':
                raise LaunchBlocked('Previous launch is uncertain; inspect Decepticon before any new launch')
            return self._result(job, owner, record)
        state_path = job.supervisor/'state.json'
        if state_path.exists() and json.loads(state_path.read_text()).get('opencode_pid'):
            raise LaunchBlocked('Inspect the recorded OpenCode process before switching this job')
        try:
            self.preflight(job)
        except Exception:
            raise LaunchBlocked('Job preflight failed; no launch attempted') from None
        record = {'job_id':job.id,'workflow_id':owner,'scope_digest':digest,'phase':'starting'}
        jobs.atomic_json(saved, record)
        try:
            response = self.dispatch(job)
            if response.get('engagement_name') != job.engagement:
                raise ValueError('foreign engagement')
            result = self._result(job, owner, response)
            record.update(asdict(result), phase='started')
            jobs.atomic_json(saved, record)
            return result
        except Exception:
            record['phase'] = 'uncertain'
            jobs.atomic_json(saved, record)
            # Do not persist provider output, command env, or exception strings.
            raise LaunchBlocked('Launch outcome is uncertain; inspect Decepticon before retrying') from None

    @staticmethod
    def _result(job, owner, data):
        thread, run = data.get('thread_id'), data.get('run_id')
        for value in (thread, run):
            if not isinstance(value,str): raise LaunchBlocked('Missing Decepticon handles')
            try: UUID(value)
            except ValueError: raise LaunchBlocked('Invalid Decepticon handles') from None
        return LaunchResult(job.id, owner, thread, run)
