"""Real local Temporal service + fake launch activity. No agent/provider calls."""
import asyncio
from collections import Counter
from pathlib import Path
import sys
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'scripts'))
from temporalio import activity
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker, Replayer
from orchestration.models import LaunchRequest, LaunchResult, workflow_id
from orchestration.workflows import LaunchEngagement


class WorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_launch_history_duplicates_failure_and_replay(self):
        cache = ROOT/'.local/temporal-test-bin'
        cache.mkdir(parents=True,exist_ok=True)
        env = await WorkflowEnvironment.start_local(download_dest_dir=str(cache))
        calls = Counter()
        entered = asyncio.Event()

        @activity.defn(name='launch_decepticon')
        async def fake_launch(request: LaunchRequest) -> LaunchResult:
            calls[request.job_id] += 1
            if request.job_id == 'job-fail': raise RuntimeError('synthetic launch failure')
            if calls['job-one'] and calls['job-two']: entered.set()
            await asyncio.wait_for(entered.wait(),5)
            return LaunchResult(request.job_id,workflow_id(request.job_id),str(uuid4()),str(uuid4()))

        try:
            async with Worker(env.client,task_queue='offline-launch-test',workflows=[LaunchEngagement],activities=[fake_launch]):
                handles=[]
                for name in ['job-one','job-two']:
                    handles.append(await env.client.start_workflow(LaunchEngagement.run,LaunchRequest(name),
                        id=workflow_id(name),task_queue='offline-launch-test',
                        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE))
                results=await asyncio.wait_for(asyncio.gather(*(handle.result() for handle in handles)),20)
                self.assertEqual({row.job_id for row in results},{'job-one','job-two'})
                self.assertNotEqual(results[0].thread_id,results[1].thread_id)
                with self.assertRaises(WorkflowAlreadyStartedError):
                    await env.client.start_workflow(LaunchEngagement.run,LaunchRequest('job-one'),
                        id=workflow_id('job-one'),task_queue='offline-launch-test',
                        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE)
                failed=await env.client.start_workflow(LaunchEngagement.run,LaunchRequest('job-fail'),
                    id=workflow_id('job-fail'),task_queue='offline-launch-test')
                with self.assertRaises(WorkflowFailureError): await asyncio.wait_for(failed.result(),20)
                self.assertEqual(calls,{'job-one':1,'job-two':1,'job-fail':1})
                histories=[await handle.fetch_history() for handle in handles]
            # Stored results remain available after the worker shuts down.
            for handle,result in zip(handles,results):
                restored=await env.client.get_workflow_handle(handle.id,result_type=LaunchResult).result()
                self.assertEqual(restored,result)
            # Replay actual recorded histories without dispatching another activity.
            replayer=Replayer(workflows=[LaunchEngagement])
            for history in histories: await replayer.replay_workflow(history)
            self.assertEqual(calls,{'job-one':1,'job-two':1,'job-fail':1})
        finally:
            await env.shutdown()
