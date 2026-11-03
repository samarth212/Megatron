"""Offline polling/report/stop checks. Fake SDK responses; no providers."""
import contextlib
from dataclasses import asdict
import io
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock,patch
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
import jobs
from orchestration.launcher import Launcher
from orchestration.monitor import Monitor,MonitorBlocked,MonitorUnavailable,STOP_SCRIPT


class MonitorTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)
        self.a,self.b=[jobs.create(self.root,'local-lab',name) for name in ['job-one','job-two']]
        for job in [self.a,self.b]: jobs.atomic_json(job.workspace/'plan/roe.json',{'stop_after_verified_findings':1})
        launcher=Launcher(self.root,preflight=lambda _:None,
            dispatch=lambda job:{'engagement_name':job.id,'thread_id':str(uuid4()),'run_id':str(uuid4())})
        self.handles=launcher.launch(self.a.id)
        self.response={'engagement_name':self.a.id,'run_id':self.handles.run_id,
            'latest_run_id':self.handles.run_id,'status':'running','progress':'a'*64}
        self.calls=[]
        def fetch(job,handles):
            self.calls.append((job.id,handles.run_id));return dict(self.response)
        self.stops=[]
        def interrupt(job,handles):
            self.stops.append((job.id,handles.run_id));return {'run_id':handles.run_id,'status':'interrupted'}
        self.fences=[];self.halts=[]
        def fence(job,handles):self.fences.append(job.id)
        def halt(job,handles):self.halts.append(job.id);return True
        self.monitor=Monitor(self.root,fetch=fetch,interrupt=interrupt,fence=fence,halt=halt)

    def report(self,job):
        (job.workspace/'report').mkdir(parents=True,exist_ok=True)
        (job.workspace/'findings').mkdir(parents=True,exist_ok=True)
        (job.workspace/'report/draft.md').write_text('Scripted fixture; no vulnerability claim')
        (job.workspace/'findings/FIND-001.md').write_text('---\ntest_fixture: true\nverification_status: verified\n---\nFixture')
        if job.id == self.a.id:
            from test_native_completion import fixture
            self.response.update(fixture(job,self.handles))

    def test_poll_uses_saved_run_and_never_finishes_an_active_run(self):
        self.report(self.a)
        result=self.monitor.poll(self.handles)
        self.assertEqual(result.status,'running');self.assertEqual(result.reports,[])
        self.assertEqual(self.calls,[(self.a.id,self.handles.run_id)])

    def test_success_returns_only_this_jobs_saved_paths(self):
        self.report(self.a);self.report(self.b)
        self.response['status']='success'
        result=self.monitor.poll(self.handles)
        self.assertEqual(len(result.reports),1);self.assertEqual(len(result.findings),1)
        for path in result.reports+result.findings:
            self.assertIn('/job-one/',path);self.assertNotIn('/job-two/',path)

    def test_foreign_report_cannot_complete_this_job(self):
        self.report(self.b);self.response['status']='success'
        self.assertEqual(self.monitor.poll(self.handles).reports,[])

    def test_symlink_report_cannot_complete_this_job(self):
        self.report(self.a)
        report=self.a.workspace/'report/draft.md';report.unlink()
        (self.root/'outside.md').write_text('outside fixture')
        report.symlink_to(self.root/'outside.md')
        self.response['status']='success'
        self.assertEqual(self.monitor.poll(self.handles).reports,[])

    def test_foreign_thread_or_replaced_run_is_blocked(self):
        for key,value in [('engagement_name',self.b.id),('run_id',str(uuid4())),('latest_run_id',str(uuid4()))]:
            original=self.response[key];self.response[key]=value
            with self.subTest(key=key),self.assertRaises(MonitorBlocked): self.monitor.poll(self.handles)
            self.response[key]=original

    def test_scope_edit_blocks_poll_but_allows_stopping_saved_run(self):
        jobs.atomic_json(self.a.workspace/'plan/roe.json',{'changed':True})
        with self.assertRaisesRegex(MonitorBlocked,'scope changed'): self.monitor.poll(self.handles)
        self.assertTrue(self.monitor.stop(self.handles).stopped)
        self.assertEqual(self.stops,[(self.a.id,self.handles.run_id)])

    def test_foreign_handles_never_fetch_or_stop(self):
        from dataclasses import replace
        other=replace(self.handles,run_id=str(uuid4()))
        with self.assertRaises(MonitorBlocked): self.monitor.poll(other)
        with self.assertRaises(MonitorBlocked): self.monitor.stop(other)
        self.assertEqual(self.calls,[]);self.assertEqual(self.stops,[])

    def test_busy_controller_retries_poll_but_does_not_block_exact_run_stop(self):
        with jobs.lock(self.a,'controller'):
            with self.assertRaises(MonitorUnavailable):self.monitor.poll(self.handles)
            self.assertTrue(self.monitor.stop(self.handles).stopped)
        self.assertEqual(self.calls,[])
        self.assertEqual(self.stops,[(self.a.id,self.handles.run_id)])

    def test_network_poll_does_not_hold_controller_and_revalidates_scope(self):
        def fetch(job,handles):
            with jobs.lock(job,'controller',blocking=False):
                jobs.atomic_json(job.workspace/'plan/roe.json',{'changed':True})
            self.assertTrue(self.monitor.stop(handles).stopped)
            return dict(self.response)
        self.monitor.fetch=fetch
        with self.assertRaisesRegex(MonitorBlocked,'scope changed'):
            self.monitor.poll(self.handles)

    def test_read_outage_is_sanitized_and_never_relaunches(self):
        def fail(*_):raise TimeoutError('secret-provider-value')
        self.monitor.fetch=fail
        with self.assertRaises(MonitorUnavailable) as caught:self.monitor.poll(self.handles)
        self.assertNotIn('secret-provider-value',str(caught.exception));self.assertEqual(self.stops,[])

    def test_planning_cutoff_reason_is_sanitized_and_bound_to_saved_thread(self):
        marker=self.a.workspace/'plan/progress-cutoff.json'
        record={'code':'planning_stalled','engagement_name':self.a.engagement,
            'thread_id':self.handles.thread_id,'planning_calls':8,'limit':8,
            'model_output':'secret-provider-value'}
        jobs.atomic_json(marker,record)
        self.assertIsNone(self.monitor.poll(self.handles).failure_reason)
        self.response['status']='error'
        reason=self.monitor.poll(self.handles).failure_reason
        self.assertIn('Planning cutoff: stopped after 8',reason)
        self.assertNotIn('secret-provider-value',reason)
        for key,value in [('thread_id','foreign'),('planning_calls','private-value'),('limit',0)]:
            jobs.atomic_json(marker,{**record,key:value})
            self.assertIsNone(self.monitor.poll(self.handles).failure_reason)

    def test_parent_interruption_does_not_confirm_running_children_stopped(self):
        self.monitor.halt=lambda job,handles:False
        self.assertFalse(self.monitor.stop(self.handles).stopped)

    def test_unavailable_parent_api_does_not_prevent_child_shutdown(self):
        def unavailable(*_):raise RuntimeError('API unavailable')
        self.monitor.interrupt=unavailable
        self.assertTrue(self.monitor.stop(self.handles).stopped)
        self.assertEqual(self.fences,[self.a.id]);self.assertEqual(self.halts,[self.a.id])

    def test_child_activity_advances_progress_without_parent_checkpoint(self):
        first=self.monitor.poll(self.handles).progress
        path=self.a.workspace/'events.jsonl'
        path.write_text('{"type":"llm.response","agent":"verifier"}\n')
        second=self.monitor.poll(self.handles).progress
        self.assertNotEqual(first,second)
        path.touch()
        self.assertEqual(second,self.monitor.poll(self.handles).progress)
        (self.b.workspace/'events.jsonl').write_text('other job progress')
        self.assertEqual(second,self.monitor.poll(self.handles).progress)

    def test_stop_fences_before_soft_cancel_and_verifies_runtime_exit(self):
        order=[]
        self.monitor.fence=lambda *_:order.append('fence')
        self.monitor.interrupt=lambda *_:order.append('interrupt') or {'run_id':self.handles.run_id,'status':'running'}
        self.monitor.halt=lambda *_:order.append('halt') or True
        self.assertTrue(self.monitor.stop(self.handles).stopped)
        self.assertEqual(order,['fence','interrupt','halt'])
        record=json.loads((self.a.supervisor/'stop-confirmation.json').read_text())
        self.assertTrue(record['runtime_stopped']);self.assertFalse(record['parent_terminal'])

    def test_counter_activity_advances_progress_without_parent_events(self):
        first=self.monitor.poll(self.handles).progress
        jobs.atomic_json(self.a.directory/'gateway/state/model-counts.json',{'forwarded':1,'blocked':0})
        self.assertNotEqual(first,self.monitor.poll(self.handles).progress)

    def test_progress_does_not_read_symlinks_outside_the_job(self):
        first=self.monitor.poll(self.handles).progress
        external=self.root/'other-events';external.write_text('not this job')
        (self.a.workspace/'events.jsonl').symlink_to(external)
        self.assertEqual(first,self.monitor.poll(self.handles).progress)

    def test_actual_stop_script_targets_saved_run_even_when_latest_is_different(self):
        runs=types.SimpleNamespace(get=AsyncMock(side_effect=[
            {'run_id':self.handles.run_id,'status':'running'},
            {'run_id':self.handles.run_id,'status':'interrupted'}]),cancel=AsyncMock())
        control=types.ModuleType('control')
        control.client=types.SimpleNamespace(_ensure_client=lambda:types.SimpleNamespace(runs=runs),
            latest_run=AsyncMock(side_effect=AssertionError('must not cancel latest run')))
        output=io.StringIO()
        with patch.dict(sys.modules,{'control':control}),patch.object(sys,'argv',['stop',json.dumps(asdict(self.handles))]),contextlib.redirect_stdout(output):
            exec(STOP_SCRIPT,{})
        runs.cancel.assert_awaited_once_with(self.handles.thread_id,self.handles.run_id,wait=False,action='interrupt')
        self.assertEqual(json.loads(output.getvalue())['status'],'interrupted')
