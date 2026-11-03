import contextlib
import io
import json
from pathlib import Path
import sys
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

    def test_deadline_is_exclusive_and_never_exceeds_authorized_window(self):
        launch_gateway.prepare(self.job,self.settings['profile'],self.settings['provider'])
        end=time.time()+30
        self.assertEqual(launch_gateway.arm(self.job,900,end),end)
        with self.assertRaises(FileExistsError):launch_gateway.arm(self.job,900,end+9999)
