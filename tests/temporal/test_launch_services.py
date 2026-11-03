"""Service admission with fake Temporal responses; no processes are started."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch
import os

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'scripts'))
import launch_services


class RealSdkReadinessTest(unittest.IsolatedAsyncioTestCase):
    async def test_versioned_worker_is_recognized_by_real_local_temporal(self):
        from temporalio.testing import WorkflowEnvironment
        from temporalio.worker import Worker
        root=Path(__file__).resolve().parents[2]
        sys.path.insert(0,str(root))
        from orchestration.activities import LaunchActivities, MonitorActivities
        from orchestration.workflows import RunEngagement
        env=await WorkflowEnvironment.start_local(download_dest_dir=str(root/'.local/temporal-test-bin'))
        try:
            launch,monitor=LaunchActivities(root),MonitorActivities(root)
            prefix=launch_services.worker_prefix(root)
            async with Worker(env.client,task_queue='megatron-launch',workflows=[RunEngagement],
                    activities=[launch.launch,monitor.poll,monitor.stop],
                    activity_executor=__import__('concurrent.futures',fromlist=['ThreadPoolExecutor']).ThreadPoolExecutor(max_workers=1),
                    identity=prefix+str(os.getpid())):
                with patch('launch_services.address',return_value=env.client.service_client.config.target_host),patch('launch_services.subprocess.Popen') as spawn:
                    result=await launch_services.ensure(root)
                    self.assertEqual(result['worker_version'],prefix)
                    spawn.assert_not_called()
        finally:
            await env.shutdown()


class ServiceReadinessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.rpc=AsyncMock()
        self.client=SimpleNamespace(service_client=SimpleNamespace(check_health=AsyncMock(return_value=True)),
            workflow_service=SimpleNamespace(describe_task_queue=self.rpc))
        for target,value in [
            ('temporalio.client.Client.connect',AsyncMock(return_value=self.client)),
            ('launch_services.worker_prefix',Mock(return_value='megatron-current-')),
            ('launch_services.socket.socket',MagicMock()),
            ('launch_services.os.kill',Mock())]:
            p=patch(target,value);p.start();self.addCleanup(p.stop)
        launch_services.socket.socket.return_value.__enter__.return_value.connect_ex.return_value=0
        self.process=patch('launch_services.subprocess.Popen');self.spawn=self.process.start();self.addCleanup(self.process.stop)
        self.spawn.return_value.poll.return_value=None

    def pollers(self, identity):
        return SimpleNamespace(pollers=[SimpleNamespace(identity=identity)] if identity else [])

    async def test_current_worker_is_reused_without_launching_any_process(self):
        self.rpc.return_value=self.pollers('megatron-current-123')
        result=await launch_services.ensure(self.root)
        self.assertEqual(result['worker_version'],'megatron-current-')
        self.spawn.assert_not_called()

    async def test_stale_worker_blocks_submission_without_restart(self):
        self.rpc.return_value=self.pollers('megatron-old-123')
        with self.assertRaisesRegex(RuntimeError,'stale'):
            await launch_services.ensure(self.root,worker_grace_seconds=0)
        self.spawn.assert_not_called()

    async def test_missing_worker_is_started_once_and_waited_for(self):
        self.rpc.side_effect=[self.pollers(None),self.pollers(None),
            self.pollers('megatron-current-123'),self.pollers('megatron-current-123')]
        with patch('launch_services.asyncio.sleep',AsyncMock()):
            await launch_services.ensure(self.root,worker_grace_seconds=0)
        self.assertEqual(self.spawn.call_count,1)
        self.assertIn('worker',self.spawn.call_args.args[0])

    async def test_dead_poller_does_not_block_new_worker(self):
        def kill(pid,signal):
            if pid==999:raise ProcessLookupError()
        with patch('launch_services.os.kill',side_effect=kill):
            self.rpc.side_effect=[self.pollers('megatron-old-999'),self.pollers('megatron-old-999'),
                self.pollers('megatron-current-123'),self.pollers('megatron-current-123')]
            with patch('launch_services.asyncio.sleep',AsyncMock()):
                await launch_services.ensure(self.root,worker_grace_seconds=0)
        self.assertEqual(self.spawn.call_count,1)
