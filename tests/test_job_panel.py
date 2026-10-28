import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import jobs,panel,service


class JobPanelTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup);self.root=Path(temporary.name)
        self.a,self.b=[jobs.create(self.root,'local-lab',name) for name in ['job-one','job-two']]
        for module in [panel,service]:
            p=patch.object(module,'ROOT',self.root);p.start();self.addCleanup(p.stop)
        p=patch.object(panel,'LOCAL',self.root/'.local');p.start();self.addCleanup(p.stop)

    def test_panel_reads_selected_workflow_and_evidence(self):
        (self.a.workspace/'findings').mkdir(parents=True)
        (self.a.workspace/'findings/a.md').write_text('---\n"verification_status": "verified"\n---\n')
        jobs.activate(self.b)
        def status(job):return {'job_id':job.id,'phase':'waiting','thread_id':job.id+'-thread'}
        with patch.object(panel,'workflow_state',side_effect=status),patch.object(panel,'worker_status',return_value={}),patch.object(panel,'compose_ps',return_value={}),patch.object(panel,'agent_activity',return_value={}):
            first,second=panel.build_status(self.a),panel.build_status(self.b)
        self.assertEqual(first['active_job'],self.a.id);self.assertEqual(first['workflow']['thread_id'],'job-one-thread')
        self.assertEqual(first['evidence']['verified'],1);self.assertEqual(second['evidence']['verified'],0)

    def test_activity_does_not_adopt_foreign_thread(self):
        with patch.object(panel,'_lg',return_value=[{'thread_id':'foreign','values':{'engagement_name':self.b.id}}]) as api:
            activity=panel.agent_activity(self.a.program,self.a)
        self.assertIsNone(activity['thread']);self.assertEqual(api.call_count,1)

    def test_commands_target_explicit_job_and_shared_worker(self):
        self.assertIn('JOB='+self.a.id,panel.action_command('start',self.a.program,self.a))
        self.assertEqual(panel.action_command('stop',self.a.program,self.a)[-2:],['--job',self.a.id])
        self.assertNotIn('--job',panel.action_command('service_start',self.a.program,self.a))
        new=panel.action_command('new_job',self.a.program,self.a)
        self.assertIn('NEW=1',new);self.assertFalse(any(arg.startswith('JOB=') for arg in new))
        definition=service.service_definition()
        self.assertEqual(definition['Label'],'local.megatron.worker')
        self.assertEqual(definition['ProgramArguments'][-1],'worker')
        self.assertNotIn('BB_JOB_ID',definition['EnvironmentVariables'])

    def test_panel_refuses_program_switch(self):
        with patch.object(panel,'list_programs',return_value=['local-lab','other']),patch.object(panel.threading,'Thread') as thread:
            code,_=panel.start_action('configure','other',self.a.id)
        self.assertEqual(code,400);thread.assert_not_called()

    def test_stop_is_available_while_an_admin_action_runs(self):
        result=types.SimpleNamespace(returncode=0,stdout='{"status":"stop_requested"}')
        with patch.object(panel,'CURRENT_JOB',{'status':'running','action':'build'}),patch.object(panel.subprocess,'run',return_value=result) as run:
            code,_=panel.start_action('stop','local-lab',self.a.id)
        self.assertEqual(code,200);self.assertEqual(run.call_args.args[0][-2:],['--job',self.a.id])

    def test_foreign_temporal_status_is_not_displayed(self):
        result=types.SimpleNamespace(returncode=0,stdout=json.dumps({'job_id':self.b.id,'phase':'waiting'}))
        with patch.object(panel.subprocess,'run',return_value=result):state=panel.workflow_state(self.a)
        self.assertEqual(state['phase'],'unavailable')
