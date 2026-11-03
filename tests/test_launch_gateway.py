import contextlib
import io
import json
from pathlib import Path
import sys
import shutil
import subprocess
import tempfile
import time
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import configure
import jobs
import launch_gateway
from launch_fixture import provision
from launch_policy import validate


class GatewayPreparationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);provision(self.root)
        target=self.root/'deployment/gateways';target.mkdir(parents=True)
        source=Path(__file__).resolve().parents[1]/'deployment/gateways/seedmoney_readonly.py'
        (target/source.name).write_bytes(source.read_bytes())
        self.settings=validate(self.root,'fixture')
        self.job=jobs.create(self.root,'fixture','gateway-job')
        with contextlib.redirect_stdout(io.StringIO()):
            configure.configure_job(self.job,provider=self.settings['provider'])

    def test_preparation_is_unarmed_and_isolated_and_cannot_reset(self):
        launch_gateway.prepare(self.job,self.settings['profile'],self.settings['provider'])
        override=json.loads((self.job.directory/'compose.override.yaml').read_text())
        self.assertTrue(override['networks']['targetnet']['internal'])
        self.assertEqual(override['services']['model-cap']['networks'],['control'])
        self.assertIn("CUSTOM_OPENAI_API_BASE='http://model-cap/v1'",self.job.stack_env.read_text())
        self.assertFalse((self.job.directory/'gateway/launch-deadline.json').exists())
        with self.assertRaises(ValueError):launch_gateway.prepare(self.job,self.settings['profile'],self.settings['provider'])

    def test_slower_program_rate_is_copied_to_gateway(self):
        path=self.job.directory/'program.json'
        program=json.loads(path.read_text())
        program['rate_limits']['min_inter_request_delay_ms']=5000
        path.write_text(json.dumps(program))
        launch_gateway.prepare(self.job,self.settings['profile'],self.settings['provider'])
        config=json.loads((self.job.directory/'gateway/config.json').read_text())
        self.assertEqual(config['min_inter_request_delay_ms'],5000)

    def test_deadline_is_exclusive_and_never_exceeds_authorized_window(self):
        launch_gateway.prepare(self.job,self.settings['profile'],self.settings['provider'])
        end=time.time()+30
        self.assertEqual(launch_gateway.arm(self.job,900,end),end)
        with self.assertRaises(FileExistsError):launch_gateway.arm(self.job,900,end+9999)

    def test_stopped_job_cannot_be_rearmed(self):
        launch_gateway.prepare(self.job,self.settings['profile'],self.settings['provider'])
        (self.job.directory/'gateway/stop.json').write_text('{"revoked":true}')
        with self.assertRaises(ValueError):launch_gateway.arm(self.job,2700,time.time()+9999)

    def test_gateway_boundary_validation_and_deny_only_probes(self):
        launch_gateway.prepare(self.job,self.settings['profile'],self.settings['provider'])
        calls=[]
        def command(args,**kwargs):
            calls.append(args)
            if args[:3]==['docker','network','inspect']:
                return json.dumps([{'Internal':True}])
            if args[:2]==['docker','inspect']:
                target='target-readonly' in args[2]
                networks=[self.job.project+'_labnet',self.job.project+'_gateway-egress'] if target else [self.job.project+'_control']
                return json.dumps([{'State':{'Running':True},'NetworkSettings':{'Networks':dict.fromkeys(networks,{})},
                    'HostConfig':{'PortBindings':{},'ReadonlyRootfs':True},'Config':{'Image':launch_gateway.IMAGE},
                    'Mounts':[{'Destination':'/config','Source':str(self.job.directory/'gateway'),'RW':False},
                        {'Destination':'/state','Source':str(self.job.directory/'gateway/state'),'RW':True}]}])
            return json.dumps({'write_methods_blocked':True})
        result=launch_gateway.verify(self.job,command)
        self.assertTrue(result['write_methods_blocked'])
        self.assertFalse((self.job.directory/'gateway/launch-deadline.json').exists())
        self.assertTrue((self.job.evidence/'gateway-preflight.json').exists())

    def test_counter_volume_from_another_job_is_rejected(self):
        launch_gateway.prepare(self.job,self.settings['profile'],self.settings['provider'])
        def command(args,**kwargs):
            return json.dumps([{'State':{'Running':True},'NetworkSettings':{'Networks':{
                self.job.project+'_labnet':{},self.job.project+'_gateway-egress':{}}},
                'HostConfig':{'PortBindings':{},'ReadonlyRootfs':True},'Config':{'Image':launch_gateway.IMAGE},
                'Mounts':[{'Destination':'/config','Source':str(self.job.directory/'gateway'),'RW':False},
                    {'Destination':'/state','Source':str(self.root/'another-job/state'),'RW':True}]}])
        with self.assertRaisesRegex(ValueError,'counters'):
            launch_gateway.verify(self.job,command)

    @unittest.skipUnless(shutil.which('docker'),'Docker CLI not installed')
    def test_real_compose_merge_keeps_targetnet_internal_and_model_proxy(self):
        launch_gateway.prepare(self.job,self.settings['profile'],self.settings['provider'])
        source=Path(__file__).resolve().parents[1]/'compose.yaml'
        (self.root/'compose.yaml').write_bytes(source.read_bytes())
        out=subprocess.run(jobs.compose(self.job)+['config','--format','json'],cwd=self.root,
            env=jobs.deployment_environment(self.job),capture_output=True,text=True,check=True)
        config=json.loads(out.stdout)
        self.assertTrue(config['networks']['targetnet']['internal'])
        self.assertTrue(config['networks']['labnet']['internal'])
        self.assertEqual(config['services']['litellm']['environment']['CUSTOM_OPENAI_API_BASE'],'http://model-cap/v1')
