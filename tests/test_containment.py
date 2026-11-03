from dataclasses import asdict
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import jobs
from orchestration.containment import Containment
from orchestration.models import LaunchResult, workflow_id


class ContainmentTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.job=jobs.create(self.root,'local-lab','contain-job')
        (self.job.directory/'gateway').mkdir()
        self.handles=LaunchResult(self.job.id,workflow_id(self.job.id),'thread','run')
        self.running=True;self.stop_works=True;self.foreign=False;self.calls=[]
        def run(args,**kwargs):
            self.calls.append(args)
            if 'ps' in args:
                self.assertIn('--no-trunc',args)
                self.assertIn('label=com.docker.compose.project='+self.job.project,args)
                return SimpleNamespace(returncode=0,stdout='container-one\n')
            if 'inspect' in args:
                info={'Id':'container-one','Config':{'Labels':{
                    'com.docker.compose.project':'other-job' if self.foreign else self.job.project,
                    'com.docker.compose.service':'sandbox'}},'State':{'Running':self.running,'Restarting':False}}
                return SimpleNamespace(returncode=0,stdout=json.dumps([info]))
            self.assertIn('stop',args)
            self.assertIn('container-one',args)
            if self.stop_works:self.running=False
            return SimpleNamespace(returncode=0,stdout='container-one\n')
        self.control=Containment(run)

    def test_stop_verifies_runtime_and_works_without_stack_secrets(self):
        self.assertFalse(self.job.stack_env.exists())
        self.control.fence(self.job,self.handles)
        self.assertTrue(self.control.halt(self.job,self.handles))
        record=json.loads((self.job.directory/'gateway/stop.json').read_text())
        self.assertEqual(record['run_id'],self.handles.run_id)
        self.assertTrue(record['revoked'])

    def test_successful_stop_command_is_not_enough_if_workers_still_run(self):
        self.stop_works=False
        self.assertFalse(self.control.halt(self.job,self.handles))

    def test_wrong_project_container_is_never_stopped(self):
        self.foreign=True
        with self.assertRaises(RuntimeError):self.control.halt(self.job,self.handles)
        self.assertFalse(any('stop' in command for command in self.calls))
