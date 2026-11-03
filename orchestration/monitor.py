"""Read-only polling and explicit interruption of one recorded Decepticon run."""
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import stat

import jobs
from native_completion import native_completion
from orchestration.launcher import Launcher
from orchestration.models import RunSnapshot, StopResult, workflow_id

TERMINAL = {'success','error','interrupted','timeout'}
ACTIVE = {'pending','running'}


def activity_progress(job, parent_progress):
    """Child events/counter bytes change during tasks before parent checkpoints do."""
    digest = hashlib.sha256(parent_progress.encode())
    paths = [job.workspace/'events.jsonl', job.directory/'gateway/state/model-counts.json',
        job.directory/'gateway/state/target-counts.json']
    for path in paths:
        try:
            if not path.resolve().is_relative_to(job.directory.resolve()):
                continue
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    continue
                stream.seek(max(0, info.st_size-65536))
                digest.update(str(path.relative_to(job.directory)).encode())
                digest.update(str(info.st_size).encode())
                digest.update(stream.read(65536))
        except OSError:
            continue
    return digest.hexdigest()

READ_SCRIPT = '''import asyncio,hashlib,json,sys
sys.path.insert(0,'/adapter')
import control
async def inspect():
    handles=json.loads(sys.argv[1])
    thread,run_id=handles['thread_id'],handles['run_id']
    run=await control.client._ensure_client().runs.get(thread,run_id)
    state=await control.client.get_state(thread)
    latest=await control.client.latest_run(thread)
    values=state.get('values') or {}
    progress=json.dumps({'messages':values.get('messages') or [],'tasks':state.get('tasks') or []},sort_keys=True,default=str)
    print(json.dumps({'engagement_name':values.get('engagement_name'),'run_id':run['run_id'],
        'latest_run_id':latest.get('run_id') if latest else None,'status':run['status'],
        'progress':hashlib.sha256(progress.encode()).hexdigest(),
        'search_receipt':values.get('search_receipt'), 'search_state':values.get('search_state'),
        'plan_revision':values.get('plan_revision')}))
asyncio.run(inspect())
'''

STOP_SCRIPT = '''import asyncio,json,sys
sys.path.insert(0,'/adapter')
import control
async def stop():
    handles=json.loads(sys.argv[1])
    thread,run_id=handles['thread_id'],handles['run_id']
    run=await control.client._ensure_client().runs.get(thread,run_id)
    if run['status'] in ('pending','running'):
        await control.client._ensure_client().runs.cancel(thread,run_id,wait=False,action='interrupt')
        run=await control.client._ensure_client().runs.get(thread,run_id)
    print(json.dumps({'run_id':run['run_id'],'status':run['status']}))
asyncio.run(stop())
'''


class MonitorBlocked(RuntimeError):
    pass


class MonitorUnavailable(RuntimeError):
    pass


class Monitor:
    def __init__(self, root, *, fetch=None, interrupt=None, fence=None, halt=None):
        from orchestration.containment import Containment
        containment = Containment()
        self.root=Path(root)
        self.fetch=fetch or (lambda job,handles:self._command(job,READ_SCRIPT,handles))
        self.interrupt=interrupt or (lambda job,handles:self._command(job,STOP_SCRIPT,handles,timeout=5))
        self.fence=fence or containment.fence
        self.halt=halt or containment.halt

    @staticmethod
    def _command(job, source, handles, *, timeout=20):
        command=jobs.compose(job,shutil.which('docker') or '/usr/local/bin/docker')
        response=subprocess.run(command+['exec','-T','langgraph','python','-c',source,json.dumps(asdict(handles))],
            cwd=job.root,env=jobs.deployment_environment(job),capture_output=True,text=True,check=True,timeout=timeout)
        return json.loads(response.stdout)

    def _validate(self, handles, *, scope=True):
        job=jobs.load(self.root,handles.job_id)
        record=json.loads((job.supervisor/'temporal-launch.json').read_text())
        if record.get('phase')!='started' or any(record.get(key)!=value for key,value in asdict(handles).items()):
            raise MonitorBlocked('Saved launch handles do not match this job')
        if handles.workflow_id!=workflow_id(job.id): raise MonitorBlocked('Workflow identity does not match this job')
        Launcher._result(job,handles.workflow_id,record)
        if scope:
            digest=hashlib.sha256((job.workspace/'plan/roe.json').read_bytes()).hexdigest()
            if digest!=record.get('scope_digest'): raise MonitorBlocked('Job scope changed after launch')
        return job

    @staticmethod
    def _failure_reason(job, handles):
        marker = job.workspace / 'plan/progress-cutoff.json'
        try:
            if (marker.is_symlink() or not marker.resolve().is_relative_to(job.workspace.resolve())
                    or marker.stat().st_size > 4096):
                return None
            record = json.loads(marker.read_text())
            count, limit = record.get('planning_calls'), record.get('limit')
            if (record.get('code') != 'planning_stalled' or record.get('engagement_name') != job.engagement
                    or record.get('thread_id') != handles.thread_id
                    or type(count) is not int or type(limit) is not int or not 1 <= limit <= count <= 128):
                return None
            return (f'Planning cutoff: stopped after {count} planning calls without a successful '
                    'specialist dispatch or new saved evidence')
        except (OSError, ValueError, AttributeError):
            return None

    def poll(self, handles):
        try:
            job=self._validate(handles)
            with jobs.lock(job,'controller',blocking=False):
                # Validate under the same lock used by reconfiguration.
                self._validate(handles)
            # A slow SDK/Docker read must not hold the launch/configuration lock
            # across Temporal retries or prevent cancellation of the exact run.
            response=self.fetch(job,handles)
            with jobs.lock(job,'controller',blocking=False):
                self._validate(handles)
                status=response.get('status')
                if response.get('run_id')!=handles.run_id or response.get('latest_run_id')!=handles.run_id:
                    raise MonitorBlocked('Saved run was replaced; manual review required')
                name=response.get('engagement_name')
                if name!=job.engagement and not (name is None and status=='pending'):
                    raise MonitorBlocked('Thread belongs to a different engagement')
                if status not in ACTIVE|TERMINAL: raise MonitorBlocked('Unrecognized Decepticon run status')
                progress=response.get('progress')
                if not isinstance(progress,str) or not re.fullmatch('[0-9a-f]{64}',progress):
                    raise MonitorBlocked('Invalid progress fingerprint')
                done=native_completion(job,handles,response) if status=='success' else None
                reason=self._failure_reason(job,handles) if status=='error' else None
                return RunSnapshot(status,activity_progress(job,progress),done['reports'] if done else [],done['verified'] if done else [],reason,done['disposition'] if done else None)
        except (MonitorBlocked,): raise
        except BlockingIOError:
            raise MonitorUnavailable('Job controller is busy; retry observation') from None
        except Exception:
            raise MonitorUnavailable('Cannot read the saved run; no launch or resume was attempted') from None

    def stop(self, handles):
        try:
            # Stopping remains allowed after scope edits; handles must still match.
            job=self._validate(handles,scope=False)
            fenced=cooperative=stopped=False
            try:
                self.fence(job,handles)
                fenced=True
            except Exception:
                pass
            try:
                response=self.interrupt(job,handles)
                cooperative=response.get('run_id')==handles.run_id and response.get('status') in TERMINAL
            except Exception:
                pass  # A dead/uncooperative API cannot veto namespace shutdown.
            try:
                stopped=self.halt(job,handles) is True
            except Exception:
                pass
            try:
                jobs.atomic_json(job.supervisor/'stop-confirmation.json', {
                    **asdict(handles),'external_calls_fenced':fenced,
                    'parent_terminal':cooperative,'runtime_stopped':stopped})
            except OSError:
                pass
            return StopResult(stopped)
        except MonitorBlocked: raise
        except BlockingIOError:
            raise MonitorBlocked('This job already has an active controller') from None
        except Exception:
            raise MonitorUnavailable('Could not confirm that the saved run stopped') from None
