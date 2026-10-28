"""Read-only polling and explicit interruption of one recorded Decepticon run."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess

import jobs
from completion import saved_completion
from orchestration.launcher import Launcher
from orchestration.models import RunSnapshot, StopResult, workflow_id

TERMINAL = {'success','error','interrupted','timeout'}
ACTIVE = {'pending','running'}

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
        'progress':hashlib.sha256(progress.encode()).hexdigest()}))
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
        await control.client._ensure_client().runs.cancel(thread,run_id,wait=True,action='interrupt')
        run=await control.client._ensure_client().runs.get(thread,run_id)
    print(json.dumps({'run_id':run['run_id'],'status':run['status']}))
asyncio.run(stop())
'''


class MonitorBlocked(RuntimeError):
    pass


class MonitorUnavailable(RuntimeError):
    pass


class Monitor:
    def __init__(self, root, *, fetch=None, interrupt=None):
        self.root=Path(root)
        self.fetch=fetch or (lambda job,handles:self._command(job,READ_SCRIPT,handles))
        self.interrupt=interrupt or (lambda job,handles:self._command(job,STOP_SCRIPT,handles))

    @staticmethod
    def _command(job, source, handles):
        command=jobs.compose(job,shutil.which('docker') or '/usr/local/bin/docker')
        response=subprocess.run(command+['exec','-T','langgraph','python','-c',source,json.dumps(asdict(handles))],
            cwd=job.root,env=jobs.deployment_environment(job),capture_output=True,text=True,check=True,timeout=20)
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
                done=saved_completion(job.root,job.workspace) if status=='success' else None
                reason=self._failure_reason(job,handles) if status=='error' else None
                return RunSnapshot(status,progress,done['reports'] if done else [],done['verified'] if done else [],reason)
        except (MonitorBlocked,): raise
        except BlockingIOError:
            raise MonitorUnavailable('Job controller is busy; retry observation') from None
        except Exception:
            raise MonitorUnavailable('Cannot read the saved run; no launch or resume was attempted') from None

    def stop(self, handles):
        try:
            # Stopping remains allowed after scope edits; handles must still match.
            job=self._validate(handles,scope=False)
            # Cancellation addresses immutable saved thread/run IDs. It must
            # remain available even while another controller or poll is stuck.
            response=self.interrupt(job,handles)
            if response.get('run_id')!=handles.run_id: raise MonitorBlocked('Stop returned a different run')
            return StopResult(response.get('status') in TERMINAL)
        except MonitorBlocked: raise
        except BlockingIOError:
            raise MonitorBlocked('This job already has an active controller') from None
        except Exception:
            raise MonitorUnavailable('Could not confirm that the saved run stopped') from None
