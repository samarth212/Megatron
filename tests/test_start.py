"""Exercise the launcher pipeline without Docker, providers, or target traffic."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import jobs
from start import Actions, LaunchError, STAGES, launch
from launch_fixture import provision


class FakeActions(Actions):
    calls = []
    failure = None

    def step(self, name):
        self.calls.append(name)
        if name == self.failure:
            raise LaunchError('SYNTHETIC_FAILURE','Synthetic '+name+' failure')
        return {'status':'submitted'}

    def images(self):return self.step('images')
    def configure(self):return self.step('configure')
    def services(self):return self.step('services')
    def stack(self):return self.step('stack')
    def preflight(self):return self.step('preflight')
    def gateway(self):return self.step('gateway')
    def submit(self):return self.step('submit')
    def cleanup(self):return self.step('cleanup')


class StartTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);provision(self.root)
        FakeActions.calls=[];FakeActions.failure=None
        self.events=[]

    def launch(self, **kwargs):
        return launch(self.root,program='fixture',model='fixture-glm',approved=True,
            emit=self.events.append,actions_factory=FakeActions,**kwargs)

    def test_pipeline_submits_once_and_request_replay_does_not_reset_jobs(self):
        first=self.launch(request_id='request-one')
        second=self.launch(request_id='request-one')
        self.assertEqual(first,second)
        self.assertEqual(FakeActions.calls,STAGES[1:])
        self.assertEqual(len(list((self.root/'.local/jobs').glob('*/job.json'))),1)
        self.assertIn('workflow_id',first)

    def test_no_approval_never_creates_job_or_starts_services(self):
        with self.assertRaises(LaunchError) as caught:
            launch(self.root,program='fixture',emit=self.events.append,actions_factory=FakeActions)
        self.assertEqual(caught.exception.code,'APPROVAL_REQUIRED')
        self.assertEqual(FakeActions.calls,[])
        self.assertFalse((self.root/'.local/jobs').exists())

    def test_failed_preflight_stops_only_own_stack_and_never_submits(self):
        FakeActions.failure='preflight'
        with self.assertRaises(LaunchError):self.launch(request_id='request-fail')
        self.assertEqual(FakeActions.calls[-1],'cleanup')
        self.assertNotIn('submit',FakeActions.calls)
        saved=json.loads((self.root/'.local/launches/request-fail/result.json').read_text())
        self.assertEqual(saved['stage'],'preflight')
        self.assertEqual(saved['cleanup'],'job_stack_stopped')
        calls=list(FakeActions.calls)
        with self.assertRaises(LaunchError) as caught:self.launch(request_id='request-fail')
        self.assertEqual(caught.exception.code,'REQUEST_INCOMPLETE')
        self.assertEqual(FakeActions.calls,calls)

    def test_ambiguous_submission_is_not_retried_and_keeps_identity(self):
        FakeActions.failure='submit'
        with self.assertRaises(LaunchError):self.launch(request_id='uncertain-request')
        saved=json.loads((self.root/'.local/launches/uncertain-request/result.json').read_text())
        self.assertTrue(saved['submission_may_have_started'])
        self.assertTrue(saved['job_id'])
        self.assertEqual(FakeActions.calls.count('submit'),1)

    def test_command_error_logs_redact_provider_credentials(self):
        directory=self.root/'diagnostics';directory.mkdir()
        actions=Actions(self.root,directory)
        actions.settings={'provider':{'api_key':'synthetic-secret-key'}}
        with patch('start.subprocess.run',return_value=subprocess.CompletedProcess([],1,
                stdout='synthetic-secret-key',stderr='configuration failure')):
            with self.assertRaises(LaunchError):actions.command(['fake-command'])
        text=(directory/'commands.log').read_text()
        self.assertNotIn('synthetic-secret-key',text)
        self.assertIn('configuration failure',text)

    def test_events_are_structured_and_exclude_provider_details(self):
        result=self.launch(request_id='event-request')
        events=[json.loads(l) for l in Path(result['logs']).read_text().splitlines()]
        self.assertEqual([e['stage'] for e in events if e['status']=='passed'],STAGES)
        self.assertNotIn('synthetic-secret-key',json.dumps(events))

    def test_streamed_startup_errors_are_saved_and_redacted(self):
        directory=self.root/'stream-logs';directory.mkdir()
        actions=Actions(self.root,directory)
        actions.settings={'provider':{'api_key':'synthetic-secret-key'}}
        with self.assertRaises(LaunchError):
            actions.command([sys.executable,'-c',"print('startup synthetic-secret-key failure',flush=True); raise SystemExit(7)"],live=True)
        text=(directory/'commands.log').read_text()
        self.assertIn('startup [REDACTED] failure',text)
        self.assertNotIn('synthetic-secret-key',text)
