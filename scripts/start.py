#!/usr/bin/env python3
"""One deterministic admission path for CLI and future frontend callers.

No model is invoked until Temporal accepts the fresh job. Launch requests and
stage events are private local JSON, with explicit idempotency and no auto-retry.
"""
import argparse
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
import traceback
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))

import approve
import configure
import jobs
import launch_gateway
import programs
from fork_source import verify_runtime

ROOT = Path(__file__).resolve().parents[1]
STAGES = ['validate', 'images', 'configure', 'services', 'stack', 'preflight', 'gateway', 'submit']


from launch_policy import LaunchError, validate, validate_snapshot


class Actions:
    def __init__(self, root, directory):
        self.root, self.directory = root, directory
        self.job = None
        self.settings = None

    def scrub(self, text):
        secrets = [self.settings['provider']['api_key']] if self.settings else []
        if self.job and (self.job.secrets / 'runtime.json').exists():
            secrets.extend(json.loads((self.job.secrets / 'runtime.json').read_text()).values())
        for secret in secrets:
            if isinstance(secret, str) and secret:
                text = text.replace(secret, '[REDACTED]')
        return text

    def command(self, args, *, job=None, timeout=60, live=False):
        # Record the operation, never its environment, keys or command arguments.
        self.log_output('Running ' + Path(str(args[0])).name)
        if live:
            return self.stream_command(args, job=job, timeout=timeout)
        try:
            result = subprocess.run(args, cwd=self.root,
                env=jobs.deployment_environment(job) if job else None,
                capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            self.log_output((error.stdout or b'') if isinstance(error.stdout, bytes) else (error.stdout or ''))
            self.log_output((error.stderr or b'') if isinstance(error.stderr, bytes) else (error.stderr or ''))
            raise LaunchError('COMMAND_TIMEOUT', 'Command timed out; inspect commands.log. Submission is never retried automatically') from None
        if result.returncode:
            self.log_output(result.stdout + '\n' + result.stderr)
            raise LaunchError('COMMAND_FAILED', 'Command failed; inspect commands.log for sanitized diagnostics')
        return result.stdout

    def stream_command(self, args, *, job, timeout):
        process = subprocess.Popen(args, cwd=self.root,
            env=jobs.deployment_environment(job) if job else None,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        output = []

        def drain():
            for line in process.stdout:
                output.append(line)
                self.log_output(line.rstrip('\n'))
            process.stdout.close()

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            process.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            process.kill()
            process.wait()
            reader.join(timeout=3)
            if isinstance(error, KeyboardInterrupt):
                raise
            raise LaunchError('COMMAND_TIMEOUT', 'Startup command timed out; inspect commands.log') from None
        reader.join(timeout=3)
        if process.returncode:
            raise LaunchError('COMMAND_FAILED', 'Startup command failed; inspect commands.log')
        return ''.join(output)

    def log_output(self, text):
        if isinstance(text, bytes):
            text = text.decode(errors='replace')
        path = self.directory / 'commands.log'
        with path.open('a') as output:
            os.chmod(path, 0o600)
            output.write(self.scrub(text)[-30000:] + '\n')

    def images(self):
        for tag in ['megatron-langgraph:local-fork', 'megatron-litellm:local-fork', 'megatron-sandbox:local-fork']:
            info = json.loads(self.command(['docker', 'image', 'inspect', tag]))[0]
            verify_runtime(self.root, info)

    def configure(self):
        with contextlib.redirect_stdout(io.StringIO()):
            configure.configure_job(self.job, provider=self.settings['provider'])
        validate_snapshot(self.job, self.settings)
        launch_gateway.prepare(self.job, self.settings['profile'], self.settings['provider'])
        approve.approve(self.job.workspace / '.red-approved', self.job.workspace / 'plan/roe.json')

    def services(self):
        directory = self.root / '.local/temporal'
        directory.mkdir(parents=True, exist_ok=True)
        import fcntl
        with (directory / 'startup.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.command([str(self.root / '.local/temporal-venv/bin/python'), 'scripts/launch_services.py'], timeout=55)

    def stack(self):
        self.command(jobs.compose(self.job) + ['up', '-d', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '360'], job=self.job, timeout=390, live=True)

    def preflight(self):
        self.command([sys.executable, 'scripts/preflight.py', '--job', self.job.id], timeout=90)

    def gateway(self):
        return launch_gateway.verify(self.job, self.command)

    def submit(self):
        current = validate(self.root, self.job.program, self.settings['provider']['model'])
        if current['fingerprint'] != self.settings['fingerprint']:
            raise LaunchError('POLICY_CHANGED', 'Program, scope, provider or limits changed during setup; no submission attempted')
        validate_snapshot(self.job, self.settings, gateway=True)
        limits = self.settings['profile']['limits']
        deadline = launch_gateway.arm(self.job, limits['max_seconds'], self.settings['window_end'])
        args = [str(self.root / '.local/temporal-venv/bin/python'), 'scripts/temporal_jobs.py', 'start', '--job', self.job.id,
            '--max-seconds', str(limits['max_seconds']), '--stall-seconds', str(limits['stall_seconds']), '--poll-seconds', str(limits['poll_seconds'])]
        output = json.loads(self.command(args, timeout=15))
        if (output.get('status') != 'submitted' or output.get('job_id') != self.job.id
                or output.get('workflow_id') != 'megatron-launch-' + self.job.id):
            raise LaunchError('SUBMISSION_UNCERTAIN', 'Fresh submission was not acknowledged; inspect saved workflow identity before any retry')
        return {**output, 'deadline': deadline}

    def cleanup(self):
        # Stopping must work even when the diagnostics disk is full/unwritable.
        if (self.job.directory/'gateway').is_dir():
            try:
                jobs.atomic_json(self.job.directory/'gateway/stop.json', {'job_id':self.job.id,'revoked':True})
            except OSError:
                pass
        result = subprocess.run(jobs.compose(self.job) + ['stop'], cwd=self.root,
            env=jobs.deployment_environment(self.job), capture_output=True, text=True, timeout=45)
        try:
            self.log_output(result.stdout + '\n' + result.stderr)
        except OSError:
            pass
        if result.returncode:
            raise LaunchError('CLEANUP_FAILED', 'Could not confirm that the job stack stopped')


def launch(root, *, program, model=None, approved=False, request_id=None, emit=None, actions_factory=Actions, policy_sha256=None):
    root = Path(root).resolve()
    request_id = jobs.validate_id(request_id or 'start-' + uuid.uuid4().hex[:12])
    directory = root / '.local/launches' / request_id
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    emit = emit or (lambda event: print(json.dumps(event), flush=True))

    def publish(payload):
        # A disconnected UI/output pipe is not a request to cancel durable work.
        try:
            emit(payload)
        except Exception as error:
            try:
                path = directory / 'observer-errors.log'
                with path.open('a') as output:
                    os.chmod(path, 0o600)
                    output.write(type(error).__name__ + '\n')
            except OSError:
                pass
    request = {'program': program, 'model': model, 'approved': approved}
    if policy_sha256 is not None:
        request['policy_sha256'] = policy_sha256
    import fcntl
    with (directory / 'request.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LaunchError('REQUEST_BUSY', 'This launch request is already being processed') from None
        receipt = directory / 'result.json'
        if receipt.exists():
            saved = json.loads(receipt.read_text())
            if saved['request'] != request:
                raise LaunchError('REQUEST_CONFLICT', 'Request ID belongs to different launch parameters')
            if saved['phase'] == 'submitted':
                publish(saved['result'])
                return saved['result']
            raise LaunchError('REQUEST_INCOMPLETE', 'Previous request did not complete; inspect its logs and saved job. It will not be relaunched')
        record = {'request_id': request_id, 'request': request, 'phase': 'starting'}
        jobs.atomic_json(receipt, record)
        actions = actions_factory(root, directory)
        stage = 'validate'
        stack_started = False

        def event(status, **details):
            entry = {'at': dt.datetime.now(dt.timezone.utc).isoformat(), 'request_id': request_id,
                'stage': stage, 'status': status, 'job_id': actions.job.id if actions.job else None,
                'diagnostics': str(directory / 'commands.log'), **details}
            with (directory / 'events.jsonl').open('a') as output:
                os.chmod(directory / 'events.jsonl', 0o600)
                output.write(json.dumps(entry) + '\n')
            publish(entry)

        try:
            event('started')
            actions.settings = validate(root, program, model)
            if policy_sha256 is not None and policy_sha256 != actions.settings['fingerprint']:
                raise LaunchError('POLICY_CHANGED', 'Approved scope or settings changed before launch; review them again')
            if approved is not True:
                raise LaunchError('APPROVAL_REQUIRED', 'Read the program scope and launch profile, then rerun with --approve to authorize this fresh bounded job')
            event('passed')
            for stage in STAGES[1:]:
                event('started')
                if stage == 'configure':
                    actions.job = jobs.create(root, program)
                    record['job_id'] = actions.job.id
                    record['policy_sha256'] = actions.settings['fingerprint']
                    jobs.atomic_json(receipt, record)
                record['stage'] = stage
                jobs.atomic_json(receipt, record)
                if stage == 'stack':
                    stack_started = True
                value = getattr(actions, stage)()
                event('passed')
            job = actions.job
            result = {'status': 'submitted', 'request_id': request_id, 'job_id': job.id,
                'workflow_id': 'megatron-launch-' + job.id, 'model': actions.settings['provider']['model'],
                'logs': str(directory / 'events.jsonl'), 'diagnostics': str(directory / 'commands.log'),
                'api': job.api, 'limits': actions.settings['profile']['limits'],
                'monitor_commands': [f'make status JOB={job.id}', f'make result JOB={job.id}', f'make stop JOB={job.id}',
                    f'tail -f {job.workspace}/events.jsonl',
                    f'python3 scripts/stack.py --job {job.id} logs -f --tail 100 langgraph target-readonly model-cap']}
            record.update(phase='submitted', result=result)
            jobs.atomic_json(receipt, record)
            publish(result)
            return result
        except (Exception, KeyboardInterrupt) as error:
            code = 'LAUNCH_INTERRUPTED' if isinstance(error, KeyboardInterrupt) else getattr(error, 'code', 'STAGE_FAILED')
            message = ('Launch interrupted; inspect the recorded cleanup result' if isinstance(error, KeyboardInterrupt)
                else str(error) if isinstance(error, LaunchError)
                else f'{type(error).__name__} during {stage}; inspect commands.log and configuration')
            cleanup = 'not_needed'
            if stack_started:
                try:
                    actions.cleanup()
                    cleanup = 'job_stack_stopped'
                except (Exception, KeyboardInterrupt):
                    cleanup = 'unconfirmed_stop_required'
            # Diagnostics are best effort after cleanup, never its prerequisite.
            try:
                if not isinstance(error, LaunchError):
                    actions.log_output(traceback.format_exc())
                event('failed', code=code, message=message)
            except OSError:
                pass
            record.update(phase='failed', stage=stage, code=code, message=message, cleanup=cleanup,
                submission_may_have_started=stage == 'submit')
            try:
                jobs.atomic_json(receipt, record)
                journal_saved = True
            except OSError:
                journal_saved = False
            publish({'status': 'failed', 'request_id': request_id, 'job_id': record.get('job_id'),
                'stage': stage, 'code': code, 'message': message, 'cleanup': cleanup,
                'submission_may_have_started': stage == 'submit', 'journal_saved': journal_saved, 'logs': str(directory)})
            raise LaunchError(code, message) from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--program', required=True)
    parser.add_argument('--model')
    parser.add_argument('--approve', action='store_true', help='Explicit approval of this program, profile, provider and fresh bounded run')
    parser.add_argument('--request-id', help='Idempotency key for UI/CLI retries; never reset a failed or submitted request')
    parser.add_argument('--policy-sha256', help='Bind browser approval to the displayed launch settings')
    parser.add_argument('--check', action='store_true', help='Validate policy locally without creating a job, starting services or making requests')
    args = parser.parse_args()
    # SIGTERM should follow the same cleanup path as Ctrl-C. SIGKILL cannot be handled.
    previous = signal.getsignal(signal.SIGTERM)
    def terminate(_signum, _frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, terminate)
    try:
        if args.check:
            settings = validate(ROOT, args.program, args.model)
            print(json.dumps({'status': 'policy_valid', 'program': args.program,
                'model': settings['provider']['model'], 'limits': settings['profile']['limits']}))
        else:
            launch(ROOT, program=args.program, model=args.model, approved=args.approve, request_id=args.request_id, policy_sha256=args.policy_sha256)
    except Exception as error:
        print(json.dumps({'status': 'failed', 'code': getattr(error, 'code', 'CONFIG_INVALID'),
            'message': str(error) if isinstance(error, LaunchError) else 'Invalid or missing local launch configuration; inspect the profile and provider file'}), file=sys.stderr)
        return 130 if getattr(error, 'code', None) == 'LAUNCH_INTERRUPTED' else 1
    finally:
        signal.signal(signal.SIGTERM, previous)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
