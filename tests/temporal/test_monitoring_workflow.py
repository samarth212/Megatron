"""Real Temporal timers/history with scripted activities; no model calls."""
import asyncio
from collections import Counter
from pathlib import Path
import sys
import unittest
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker,Replayer
from orchestration.models import LaunchResult,LaunchRequest,EngagementRequest,RunSnapshot,StopResult,workflow_id
from orchestration.workflows import RunEngagement


class MonitoringWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        cache=ROOT/'.local/temporal-test-bin';cache.mkdir(parents=True,exist_ok=True)
        self.env=await WorkflowEnvironment.start_local(download_dest_dir=str(cache))
        self.launches=Counter();self.polls=Counter();self.stops=[];self.handles={};self.complete=set()
        self.seen=[];self.queue='offline-monitor-test'

        @activity.defn(name='launch_decepticon')
        async def launch(request:LaunchRequest)->LaunchResult:
            self.launches[request.job_id]+=1
            handles=LaunchResult(request.job_id,workflow_id(request.job_id),str(uuid4()),str(uuid4()))
            self.handles[request.job_id]=handles
            return handles

        @activity.defn(name='poll_decepticon')
        async def poll(handles:LaunchResult)->RunSnapshot:
            self.assertEqual(handles,self.handles[handles.job_id])
            self.seen.append(handles);self.polls[handles.job_id]+=1
            if handles.job_id=='job-error':return RunSnapshot('error','a'*64)
            if handles.job_id=='job-interrupted-alive':return RunSnapshot('interrupted','a'*64)
            if handles.job_id=='job-planning':
                return RunSnapshot('error','a'*64,failure_reason='Planning cutoff: stopped after 8 planning calls without a successful specialist dispatch or new saved evidence')
            if handles.job_id=='job-negative':
                return RunSnapshot('success','b'*64,['job-negative/report/draft.md'],[],completion_disposition='scope_complete')
            if handles.job_id=='job-incomplete':return RunSnapshot('success','a'*64)
            if handles.job_id=='job-unreachable':raise ApplicationError('synthetic read failure',non_retryable=True)
            if handles.job_id in self.complete:
                return RunSnapshot('success','b'*64,[handles.job_id+'/report/draft.md'],[handles.job_id+'/findings/FIND-001.md'],completion_disposition='goal_met')
            digest=f'{self.polls[handles.job_id]:064x}' if handles.job_id in ('job-deadline','job-child-progress') else 'a'*64
            return RunSnapshot('running',digest)

        @activity.defn(name='stop_decepticon')
        async def stop(handles:LaunchResult)->StopResult:
            self.assertEqual(handles,self.handles[handles.job_id]);self.stops.append(handles.job_id)
            return StopResult(handles.job_id not in ('job-stop-fails','job-interrupted-alive'))

        self.activities=[launch,poll,stop]

    async def asyncTearDown(self):await self.env.shutdown()

    def worker(self):
        return Worker(self.env.client,task_queue=self.queue,workflows=[RunEngagement],activities=self.activities)

    async def start(self,job,*,stall=30,maximum=60):
        return await self.env.client.start_workflow(RunEngagement.run,EngagementRequest(job,1,stall,maximum),
            id=workflow_id(job),task_queue=self.queue)

    async def wait_phase(self,handle,phase):
        async def wait():
            while True:
                value=await handle.query(RunEngagement.status)
                if value['phase']==phase:return value
                await asyncio.sleep(.01)
        return await asyncio.wait_for(wait(),10)

    async def test_two_jobs_resume_after_worker_restart_without_relaunch(self):
        async with self.worker():
            handles=[await self.start(job) for job in ['job-one','job-two']]
            before=await asyncio.gather(*(self.wait_phase(handle,'waiting') for handle in handles))
            first_handles=dict(self.handles)
        # Both workflows are waiting on durable timers while no worker is running.
        self.complete.update(['job-one','job-two'])
        async with self.worker():
            results=await asyncio.wait_for(asyncio.gather(*(handle.result() for handle in handles)),15)
            histories=[await handle.fetch_history() for handle in handles]
        self.assertEqual(self.launches,{'job-one':1,'job-two':1})
        self.assertEqual(self.handles,first_handles)
        for result,state in zip(results,before):
            self.assertEqual(result.status,'ready_for_review')
            self.assertEqual(result.thread_id,state['thread_id']);self.assertEqual(result.run_id,state['run_id'])
            self.assertTrue(all(path.startswith(result.job_id+'/') for path in result.reports+result.findings))
        counts=dict(self.polls)
        for history in histories:await Replayer(workflows=[RunEngagement]).replay_workflow(history)
        self.assertEqual(dict(self.polls),counts)
        self.assertEqual(self.stops,[])

    async def test_stopping_one_job_leaves_other_job_running(self):
        async with self.worker():
            one,two=[await self.start(job) for job in ['job-one','job-two']]
            await asyncio.gather(self.wait_phase(one,'waiting'),self.wait_phase(two,'waiting'))
            await one.signal(RunEngagement.request_stop)
            result=await asyncio.wait_for(one.result(),10)
            self.assertEqual(result.status,'cancelled');self.assertTrue(result.stop_confirmed)
            self.assertEqual(self.stops,['job-one'])
            self.assertEqual((await two.query(RunEngagement.status))['phase'],'waiting')
            self.complete.add('job-two')
            self.assertEqual((await asyncio.wait_for(two.result(),10)).status,'ready_for_review')
        self.assertEqual(self.launches,{'job-one':1,'job-two':1})

    async def test_failure_stall_deadline_missing_report_and_unconfirmed_stop(self):
        async with self.worker():
            error=await self.start('job-error')
            planning=await self.start('job-planning')
            incomplete=await self.start('job-incomplete')
            unreachable=await self.start('job-unreachable')
            stalled=await self.start('job-stalled',stall=1,maximum=5)
            deadline=await self.start('job-deadline',stall=2,maximum=2)
            interrupted=await self.start('job-interrupted-alive')
            unconfirmed=await self.start('job-stop-fails')
            await self.wait_phase(unconfirmed,'waiting')
            await unconfirmed.signal(RunEngagement.request_stop)
            results=await asyncio.wait_for(asyncio.gather(*(handle.result() for handle in
                [error,planning,incomplete,unreachable,stalled,deadline,interrupted,unconfirmed])),15)
            history=await planning.fetch_history()
        self.assertEqual([row.status for row in results],['failed','failed','needs_attention','needs_attention','stalled','timed_out','needs_attention','needs_attention'])
        self.assertEqual(results[0].reason,'Decepticon run ended with status error')
        self.assertIn('Planning cutoff: stopped after 8',results[1].reason)
        self.assertTrue(results[1].stop_confirmed)
        await Replayer(workflows=[RunEngagement]).replay_workflow(history)
        self.assertFalse(results[-1].stop_confirmed)
        self.assertIn('could not confirm',results[-1].reason)
        self.assertFalse(results[-2].stop_confirmed)
        self.assertCountEqual(self.stops,['job-error','job-planning','job-incomplete','job-unreachable','job-stalled','job-deadline','job-interrupted-alive','job-stop-fails'])
        self.assertTrue(all(count==1 for count in self.launches.values()))

    async def test_child_progress_keeps_job_alive_until_report(self):
        async with self.worker():
            handle=await self.start('job-child-progress',stall=2,maximum=12)
            while self.polls['job-child-progress']<4:
                await asyncio.sleep(.1)
            self.complete.add('job-child-progress')
            result=await asyncio.wait_for(handle.result(),10)
        self.assertEqual(result.status,'ready_for_review')
        self.assertNotIn('job-child-progress',self.stops)

    async def test_bounded_negative_scope_is_not_a_verified_goal(self):
        async with self.worker():
            handle=await self.start('job-negative')
            result=await asyncio.wait_for(handle.result(),10)
            history=await handle.fetch_history()
        self.assertEqual(result.status,'completed_scope')
        self.assertEqual(result.findings,[])
        self.assertEqual(result.reports,['job-negative/report/draft.md'])
        await Replayer(workflows=[RunEngagement]).replay_workflow(history)
