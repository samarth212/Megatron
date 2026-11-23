"""Start local Temporal services when absent; verify worker code before admission."""
import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time

from temporal_jobs import address
from worker_version import worker_prefix


async def ensure(root, *, worker_grace_seconds=2):
    from temporalio.client import Client
    from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
    from temporalio.api.taskqueue.v1 import TaskQueue
    from temporalio.api.enums.v1 import TaskQueueType
    root = Path(root)
    directory = root / '.local/temporal'
    directory.mkdir(parents=True, exist_ok=True)
    processes = []

    def spawn(command, name):
        path = directory / (name + '.log')
        with path.open('ab') as log:
            os.chmod(path, 0o600)
            process = subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        processes.append(process)
        return process

    endpoint = address()
    host, port = endpoint.rsplit(':', 1)
    with socket.socket() as sock:
        sock.settimeout(1)
        absent = sock.connect_ex((host, int(port))) != 0
    if absent:
        executable = shutil.which('temporal')
        if executable is None:
            cached = sorted((root / '.local/temporal-test-bin').glob('temporal-sdk-python-*'))
            executable = next((str(p) for p in cached if p.is_file() and os.access(p, os.X_OK)), None)
        if not executable:
            raise RuntimeError('Temporal CLI missing; install Temporal CLI before launch')
        spawn([executable, 'server', 'start-dev', '--ip', host, '--port', port,
            '--headless', '--db-filename', str(root / '.local/temporal.db')], 'server')
    until = time.monotonic() + 25
    while True:
        try:
            client = await asyncio.wait_for(Client.connect(endpoint), 3)
            if not await client.service_client.check_health(timeout=timedelta(seconds=3)):
                raise RuntimeError('Temporal health check failed')
            break
        except Exception:
            if time.monotonic() >= until:
                raise RuntimeError('Temporal unavailable; inspect .local/temporal/server.log') from None
            await asyncio.sleep(.5)
    prefix = worker_prefix(root)
    spawned = False
    spawn_after = time.monotonic() + worker_grace_seconds
    until = time.monotonic() + 45
    while True:
        responses = []
        for queue_type in [TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW]:
            response = await client.workflow_service.describe_task_queue(DescribeTaskQueueRequest(
                namespace='default', task_queue=TaskQueue(name='megatron-launch'), task_queue_type=queue_type), timeout=timedelta(seconds=3))
            responses.append(response)
        # Pollers linger after exit. Only a demonstrably live local PID is trusted.
        active = []
        for response in responses:
            for poller in response.pollers:
                identity = poller.identity
                pid = identity.rsplit('-', 1)[-1] if identity.startswith('megatron-') else identity.split('@')[0]
                try:
                    os.kill(int(pid), 0)
                    active.append(identity)
                except ProcessLookupError:
                    pass
                except (ValueError, PermissionError):
                    raise RuntimeError('Unrecognized worker on megatron-launch; stop it before deterministic launch') from None
        stale = [identity for identity in active if not identity.startswith(prefix)]
        if stale:
            # Old local workers from before a code change cannot serve this
            # launch. They are our own processes; stop them and let this
            # launcher spawn a fresh worker instead of failing the run.
            for identity in stale:
                pid = identity.rsplit('-', 1)[-1] if identity.startswith('megatron-') else identity.split('@')[0]
                try:
                    os.kill(int(pid), 15)
                except (ProcessLookupError, ValueError):
                    pass
            deadline_kill = time.monotonic() + 5
            while time.monotonic() < deadline_kill:
                await asyncio.sleep(.5)
                still = []
                for identity in stale:
                    pid = identity.rsplit('-', 1)[-1] if identity.startswith('megatron-') else identity.split('@')[0]
                    try:
                        os.kill(int(pid), 0)
                        still.append(identity)
                    except (ProcessLookupError, ValueError):
                        pass
                if not still:
                    break
                for identity in still:
                    pid = identity.rsplit('-', 1)[-1] if identity.startswith('megatron-') else identity.split('@')[0]
                    try:
                        os.kill(int(pid), 9)
                    except (ProcessLookupError, ValueError):
                        pass
                break
        if all(any(p.identity.startswith(prefix) and p.identity in active for p in r.pollers) for r in responses):
            return {'temporal': endpoint, 'worker_version': prefix, 'logs': str(directory)}
        if not spawned and time.monotonic() >= spawn_after:
            spawn([str(root / '.local/temporal-venv/bin/python'), str(root / 'scripts/temporal_jobs.py'), 'worker'], 'worker')
            spawned = True
        if time.monotonic() >= until or any(p.poll() is not None for p in processes):
            raise RuntimeError('Worker did not become ready; inspect .local/temporal/worker.log')
        await asyncio.sleep(.5)


if __name__ == '__main__':
    print(json.dumps(asyncio.run(ensure(Path(__file__).resolve().parents[1]))))
