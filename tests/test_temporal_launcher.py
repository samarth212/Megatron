"""Launch transaction checks with fake preflight and dispatch; no services/models."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import jobs
from orchestration.launcher import Launcher, LaunchBlocked


class TemporalLauncherTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.a, self.b = [jobs.create(self.root,'local-lab',name) for name in ['job-one','job-two']]
        for job in [self.a,self.b]: jobs.atomic_json(job.workspace/'plan/roe.json',{'engagement_name':job.id})
        self.calls=[]
        self.checked=[]
        def dispatch(job):
            self.calls.append(job.id)
            return {'engagement_name':job.id,'thread_id':str(uuid4()),'run_id':str(uuid4())}
        self.launcher = Launcher(self.root,preflight=lambda job:self.checked.append(job.id),dispatch=dispatch)

    def test_launch_persists_handles_and_redelivery_reuses_them(self):
        first=self.launcher.launch(self.a.id)
        second=self.launcher.launch(self.a.id)
        self.assertEqual(first,second)
        self.assertEqual(self.calls,[self.a.id])
        self.assertEqual(self.checked,[self.a.id])
        saved=self.a.supervisor/'temporal-launch.json'
        record=json.loads(saved.read_text())
        self.assertEqual(record['phase'],'started')
        self.assertEqual(record['thread_id'],first.thread_id)
        self.assertEqual(saved.stat().st_mode & 0o777,0o600)

    def test_two_jobs_can_launch_concurrently(self):
        barrier=threading.Barrier(2)
        dispatch=self.launcher.dispatch
        self.launcher.dispatch=lambda job:(barrier.wait(timeout=3),dispatch(job))[1]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(self.launcher.launch,[self.a.id,self.b.id]))
        self.assertNotEqual(results[0].thread_id,results[1].thread_id)
        self.assertEqual({row.job_id for row in results},{self.a.id,self.b.id})
        for job,result in zip([self.a,self.b],results):
            record=json.loads((job.supervisor/'temporal-launch.json').read_text())
            for key,value in asdict(result).items(): self.assertEqual(record[key],value)

    def test_controller_lock_blocks_another_launch(self):
        with jobs.lock(self.a,'controller'):
            with self.assertRaises(LaunchBlocked): self.launcher.launch(self.a.id)
        self.assertEqual(self.calls,[])

    def test_preflight_failure_never_dispatches(self):
        def fail(_): raise RuntimeError('private provider detail')
        self.launcher.preflight=fail
        with self.assertRaisesRegex(LaunchBlocked,'preflight failed'): self.launcher.launch(self.a.id)
        self.assertEqual(self.calls,[])
        self.assertFalse((self.a.supervisor/'temporal-launch.json').exists())

    def test_ambiguous_dispatch_is_not_repeated_or_leaked(self):
        calls=[]
        def fail(job):
            calls.append(job.id)
            raise TimeoutError('private-key-should-never-be-saved')
        self.launcher.dispatch=fail
        for _ in range(2):
            with self.assertRaisesRegex(LaunchBlocked,'uncertain') as error: self.launcher.launch(self.a.id)
            self.assertNotIn('private-key',str(error.exception))
        self.assertEqual(calls,[self.a.id])
        record=(self.a.supervisor/'temporal-launch.json').read_text()
        self.assertEqual(json.loads(record)['phase'],'uncertain')
        self.assertNotIn('private-key',record)

    def test_crash_after_start_marker_does_not_repeat_launch(self):
        self.launcher.launch(self.a.id)
        path=self.a.supervisor/'temporal-launch.json'
        record=json.loads(path.read_text());record['phase']='starting';jobs.atomic_json(path,record)
        with self.assertRaisesRegex(LaunchBlocked,'uncertain'): self.launcher.launch(self.a.id)
        self.assertEqual(len(self.calls),1)

    def test_changed_scope_blocks_saved_handle_reuse(self):
        self.launcher.launch(self.a.id)
        jobs.atomic_json(self.a.workspace/'plan/roe.json',{'scope':'changed'})
        with self.assertRaisesRegex(LaunchBlocked,'scope'): self.launcher.launch(self.a.id)
        self.assertEqual(len(self.calls),1)

    def test_foreign_or_invalid_response_is_not_accepted(self):
        for response in [{'engagement_name':self.b.id}, {'engagement_name':self.a.id,'thread_id':'bad','run_id':'bad'}]:
            with self.subTest(response=response):
                saved=self.a.supervisor/'temporal-launch.json'
                saved.unlink(missing_ok=True)
                self.launcher.dispatch=lambda _:response
                with self.assertRaisesRegex(LaunchBlocked,'uncertain'): self.launcher.launch(self.a.id)
                self.assertEqual(json.loads(saved.read_text())['phase'],'uncertain')

    def test_recorded_opencode_child_blocks_switching(self):
        jobs.atomic_json(self.a.supervisor/'state.json',{'opencode_pid':123})
        with self.assertRaisesRegex(LaunchBlocked,'OpenCode'): self.launcher.launch(self.a.id)
        self.assertEqual(self.calls,[])

    def test_active_job_pointer_cannot_redirect_launch(self):
        jobs.activate(self.b)
        result=self.launcher.launch(self.a.id)
        self.assertEqual(result.job_id,self.a.id)
        self.assertFalse((self.b.supervisor/'temporal-launch.json').exists())
