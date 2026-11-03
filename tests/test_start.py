"""Exercise the launcher pipeline without Docker, providers, or target traffic."""
import json
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import jobs
from start import Actions, LaunchError, STAGES, launch
from launch_fixture import provision
from launch_policy import validate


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


class InterruptedActions(FakeActions):
    def preflight(self):
        self.calls.append('preflight')
        raise KeyboardInterrupt()


class BrokenDiagnosticsActions(FakeActions):
    def preflight(self):raise RuntimeError('Synthetic preflight crash')
    def log_output(self,text):raise OSError('Synthetic full disk')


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

    def test_interrupt_stops_own_stack_and_records_failure(self):
        try:
            with self.assertRaises(LaunchError) as caught:
                launch(self.root,program='fixture',approved=True,request_id='interrupted-run',
                    emit=self.events.append,actions_factory=InterruptedActions)
        except KeyboardInterrupt:
            self.fail('Interrupt escaped without cleaning up the job')
        self.assertEqual(caught.exception.code,'LAUNCH_INTERRUPTED')
        self.assertIn('cleanup',FakeActions.calls)
        saved=json.loads((self.root/'.local/launches/interrupted-run/result.json').read_text())
        self.assertEqual(saved['cleanup'],'job_stack_stopped')

    def test_diagnostic_write_failure_cannot_prevent_cleanup(self):
        with self.assertRaises((LaunchError,OSError)):
            launch(self.root,program='fixture',approved=True,request_id='broken-diagnostics',
                emit=self.events.append,actions_factory=BrokenDiagnosticsActions)
        self.assertIn('cleanup',FakeActions.calls)

    def test_disconnected_observer_does_not_cancel_a_submission(self):
        def emit(event):raise OSError('Synthetic client disconnected')
        result=launch(self.root,program='fixture',approved=True,request_id='observer-disconnect',
            emit=emit,actions_factory=FakeActions)
        self.assertEqual(result['status'],'submitted')
        self.assertNotIn('cleanup',FakeActions.calls)

    def test_truthy_approval_string_does_not_authorize_a_run(self):
        with self.assertRaises(LaunchError) as caught:
            launch(self.root,program='fixture',approved='false',emit=self.events.append,actions_factory=FakeActions)
        self.assertEqual(caught.exception.code,'APPROVAL_REQUIRED')
        self.assertEqual(FakeActions.calls,[])

    def test_interrupt_terminates_startup_subprocess_before_cleanup(self):
        directory=self.root/'interrupted-process';directory.mkdir()
        actions=Actions(self.root,directory)
        process=Mock(stdout=io.StringIO(''))
        process.wait.side_effect=[KeyboardInterrupt(),0]
        with patch('start.subprocess.Popen',return_value=process):
            with self.assertRaises(KeyboardInterrupt):actions.command(['synthetic'],live=True)
        process.kill.assert_called_once()

    def test_real_cleanup_does_not_depend_on_writable_diagnostics(self):
        directory=self.root/'cleanup-logs';directory.mkdir()
        actions=Actions(self.root,directory)
        actions.job=jobs.create(self.root,'fixture','cleanup-job')
        with patch('start.jobs.deployment_environment',return_value={}),patch('start.subprocess.run',
                return_value=subprocess.CompletedProcess([],0,'stopped','')) as run,patch.object(actions,'log_output',side_effect=OSError('disk full')):
            actions.cleanup()
        self.assertEqual(run.call_args.args[0][-1],'stop')

    def real_actions(self):
        source=Path(__file__).resolve().parents[1]/'deployment/gateways/seedmoney_readonly.py'
        directory=self.root/'deployment/gateways';directory.mkdir(parents=True)
        (directory/source.name).write_bytes(source.read_bytes())
        logs=self.root/'real-action-logs';logs.mkdir()
        actions=Actions(self.root,logs)
        actions.job=jobs.create(self.root,'fixture','real-action-job')
        actions.settings=validate(self.root,'fixture')
        actions.configure()
        return actions

    def test_submit_rejects_modified_job_scope_before_arming(self):
        actions=self.real_actions()
        (actions.job.workspace/'scope.md').write_text('Expanded scope after approval')
        with patch.object(actions,'command') as command:
            with self.assertRaises(LaunchError) as caught:actions.submit()
        self.assertEqual(caught.exception.code,'POLICY_CHANGED')
        self.assertFalse((actions.job.directory/'gateway/launch-deadline.json').exists())
        command.assert_not_called()

    def test_submit_rejects_foreign_acknowledgement(self):
        actions=self.real_actions()
        with patch.object(actions,'command',return_value=json.dumps({'status':'submitted',
                'job_id':'other-job','workflow_id':'megatron-launch-other-job'})):
            with self.assertRaises(LaunchError) as caught:actions.submit()
        self.assertEqual(caught.exception.code,'SUBMISSION_UNCERTAIN')

    def test_submit_accepts_only_own_job_and_workflow(self):
        actions=self.real_actions()
        expected={'status':'submitted','job_id':actions.job.id,'workflow_id':'megatron-launch-'+actions.job.id}
        with patch.object(actions,'command',return_value=json.dumps(expected)) as command:
            result=actions.submit()
        self.assertEqual(result['job_id'],actions.job.id)
        self.assertEqual(command.call_count,1)

    def test_submit_rejects_changed_gateway_caps_before_arming(self):
        actions=self.real_actions()
        path=actions.job.directory/'gateway/config.json'
        config=json.loads(path.read_text());config['max_model_calls']=999
        path.write_text(json.dumps(config))
        with patch.object(actions,'command') as command:
            with self.assertRaises(LaunchError) as caught:actions.submit()
        self.assertEqual(caught.exception.code,'POLICY_CHANGED')
        command.assert_not_called()

    def test_submit_rejects_provider_route_that_bypasses_gateway(self):
        actions=self.real_actions()
        path=actions.job.stack_env
        path.write_text(path.read_text().replace('http://model-cap/v1','https://provider.invalid/v1'))
        with patch.object(actions,'command') as command:
            with self.assertRaises(LaunchError) as caught:actions.submit()
        self.assertEqual(caught.exception.code,'POLICY_CHANGED')
        command.assert_not_called()
