"""Durable launcher admission. A disconnected browser never owns the child process."""
import datetime as dt
import fcntl
import json
import os
import subprocess
import sys
import threading
import jobs
from .catalog import DashboardError, target
from .storage import read_json, tail_events
from launch_policy import validate

STAGES = {'validate': 'Checking scope and limits', 'images': 'Checking the agent runtime',
    'configure': 'Creating a private job', 'services': 'Starting the job service',
    'stack': 'Preparing the investigation environment', 'preflight': 'Checking readiness',
    'gateway': 'Checking read-only access', 'submit': 'Handing the job to Temporal'}


class Launches:
    def __init__(self, root, spawn=None):
        self.root = root
        self.spawn = spawn or subprocess.Popen

    def directory(self):
        directory = self.root/'.local/dashboard/launches'
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        return directory

    def start(self, payload):
        if set(payload) != {'request_id', 'target', 'approved', 'policy'} or payload['approved'] is not True:
            raise DashboardError('APPROVAL_REQUIRED', 'Confirm the displayed scope and limits before starting.')
        selected = target(payload['target'])
        try: identifier = jobs.validate_id(payload['request_id'])
        except ValueError: raise DashboardError('INVALID_REQUEST', 'Invalid launch request.') from None
        if not isinstance(payload['policy'], str) or len(payload['policy']) != 64:
            raise DashboardError('POLICY_CHANGED', 'Refresh the target settings before starting.', 409)
        directory = self.directory(); marker = directory/(identifier+'.json')
        with (directory/'admission.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            existing = read_json(directory, marker.name)
            if existing:
                if existing['target'] != payload['target'] or existing['policy'] != payload['policy']:
                    raise DashboardError('REQUEST_CONFLICT', 'This request belongs to a different launch.', 409)
                return self.view(identifier)
            try: settings = validate(self.root, selected['program'])
            except Exception: raise DashboardError('SETTINGS_INVALID', 'Local launch settings need attention.', 409) from None
            if settings['fingerprint'] != payload['policy']:
                raise DashboardError('POLICY_CHANGED', 'Scope or limits changed. Refresh and review them again.', 409)
            record = {'request_id': identifier, 'target': selected['id'], 'policy': payload['policy'],
                'created_at': dt.datetime.now(dt.timezone.utc).isoformat(), 'phase': 'claimed'}
            jobs.atomic_json(marker, record)
            process = None
            try:
                output = directory/(identifier+'.log')
                fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'w') as stream:
                    environment = os.environ.copy(); environment.pop('BB_JOB_ID', None)
                    process = self.spawn([sys.executable, 'scripts/start.py', '--program', selected['program'],
                        '--approve', '--request-id', identifier, '--policy-sha256', payload['policy']],
                        cwd=self.root, env=environment, stdin=subprocess.DEVNULL,
                        stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
                record.update(phase='spawned', pid=process.pid)
                jobs.atomic_json(marker, record)
            except OSError:
                record.update(phase='failed', code='LAUNCH_PROCESS_FAILED'); jobs.atomic_json(marker, record)
            if process is not None and hasattr(process, 'wait'):
                threading.Thread(target=self._reap, args=(process, marker, record), daemon=True).start()
            return self.view(identifier)

    def _reap(self, process, marker, record):
        code = process.wait()
        jobs.atomic_json(marker, {**record, 'phase': 'exited', 'returncode': code,
            'code': 'LAUNCH_PROCESS_EXITED' if code else None})

    def view(self, identifier):
        try: jobs.validate_id(identifier)
        except ValueError: raise DashboardError('REQUEST_NOT_FOUND', 'Launch not found.', 404) from None
        record = read_json(self.directory(), identifier+'.json')
        if not record: raise DashboardError('REQUEST_NOT_FOUND', 'Launch not found.', 404)
        saved = read_json(self.root/'.local/launches'/identifier, 'result.json', {})
        events = tail_events(self.root/'.local/launches'/identifier, 'events.jsonl')
        phase = saved.get('phase', record['phase'])
        if phase == 'claimed' and not record.get('pid'):
            phase = 'interrupted'  # Claimed without a child: never silently relaunch.
        if phase in {'spawned', 'starting'} and record.get('pid'):
            try:
                check = subprocess.run(['ps', '-p', str(record['pid']), '-o', 'command='],
                    capture_output=True, text=True, timeout=2)
                if check.returncode or identifier not in check.stdout or 'scripts/start.py' not in check.stdout:
                    phase = 'interrupted'
            except (OSError, subprocess.SubprocessError):
                pass
        if record['phase'] in {'exited', 'failed'} and phase not in {'submitted', 'failed'}:
            phase = 'interrupted'
        stage = saved.get('stage') or (events[-1].get('stage') if events else 'validate')
        return {'request_id': identifier, 'target': record['target'], 'created_at': record['created_at'],
            'phase': phase, 'job_id': saved.get('job_id'), 'stage': stage,
            'message': STAGES.get(stage, 'Preparing the investigation'),
            'code': saved.get('code') or record.get('code'), 'cleanup': saved.get('cleanup'),
            'activity': [{'id': e.get('stage'), 'message': STAGES.get(e.get('stage'), 'Preparing'),
                'status': e.get('status')} for e in events if e.get('status') in {'started', 'failed'}]}

    def history(self):
        rows = []
        for path in self.directory().glob('*.json'):
            try: rows.append(self.view(path.stem))
            except DashboardError: pass
        return sorted(rows, key=lambda r: r['created_at'], reverse=True)[:100]
