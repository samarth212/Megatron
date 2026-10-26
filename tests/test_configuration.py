import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import configure
import jobs
import opencode

SOURCE = Path(__file__).resolve().parents[1]


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ['lab/scope.md', 'supervisor/instructions.md']:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((SOURCE / name).read_bytes())
        jobs.atomic_json(self.root / '.local/secrets/provider.json', {
            'base_url': 'https://provider.invalid/v1', 'api_key': 'test-only', 'model': 'fixture',
        })
        for target, value in [('ROOT', self.root), ('LOCAL', self.root / '.local')]:
            p = patch.object(configure, target, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.dict(os.environ, {}, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def configure(self, *args, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            return configure.configure(*args, **kwargs)

    def test_two_same_program_jobs_keep_scope_secrets_config_and_evidence_separate(self):
        a = self.configure(job_id='job-one')
        (a.workspace / 'findings').mkdir()
        (a.workspace / 'findings/old.md').write_text('old finding')
        old_scope = (a.workspace / 'plan/roe.json').read_bytes()
        b = self.configure(job_id='job-two')
        self.assertEqual((a.workspace / 'plan/roe.json').read_bytes(), old_scope)
        self.assertFalse((b.workspace / 'findings/old.md').exists())
        for job in [a, b]:
            roe = json.loads((job.workspace / 'plan/roe.json').read_text())
            self.assertEqual(roe['engagement_name'], job.id)
            env = job.stack_env.read_text()
            self.assertIn(str(job.workspace), env)
            config = json.loads((job.supervisor / 'opencode.json').read_text())
            self.assertIn(str(job.ports['mcp']), config['mcp']['investigator']['url'])
        keys = [json.loads((j.secrets / 'runtime.json').read_text())['DECEPTICON_MCP_TOKEN'] for j in [a, b]]
        self.assertNotEqual(*keys)
        self.assertEqual(jobs.selected(self.root), b)
        self.assertFalse((self.root / '.local/engagement').exists())

    def test_default_reconfigure_preserves_selected_job_and_scope(self):
        a = self.configure(job_id='job-one')
        scope = (a.workspace / 'plan/roe.json').read_bytes()
        self.assertEqual(self.configure(), a)
        self.assertEqual((a.workspace / 'plan/roe.json').read_bytes(), scope)
        self.assertNotEqual(self.configure(new_job=True).id, a.id)

    def test_active_controller_prevents_reconfiguration(self):
        a = self.configure(job_id='job-one')
        with jobs.lock(a, 'controller', blocking=False):
            with self.assertRaises(BlockingIOError):
                self.configure(job_id=a.id)

    def test_job_cannot_change_program(self):
        a = self.configure(job_id='job-one')
        with self.assertRaises(ValueError):
            configure.configuration_job('another-program', a.id)
        self.assertEqual(jobs.load(self.root, a.id).program, 'local-lab')

    def test_changing_provider_defaults_does_not_change_an_existing_job(self):
        a = self.configure(job_id='job-one')
        jobs.atomic_json(self.root / '.local/secrets/provider.json', {
            'base_url':'https://other.invalid/v1', 'api_key':'other-test-only', 'model':'another',
        })
        b = self.configure(job_id='job-two')
        with patch.object(opencode, 'ROOT', self.root):
            self.assertEqual(opencode.environment(a)['SEVEN_API_KEY'], 'test-only')
            self.assertEqual(opencode.environment(b)['SEVEN_API_KEY'], 'other-test-only')
        one = json.loads((a.supervisor/'opencode.json').read_text())
        two = json.loads((b.supervisor/'opencode.json').read_text())
        self.assertNotEqual(one['model'], two['model'])

    def test_opencode_uses_job_credentials_and_session_storage(self):
        a = self.configure(job_id='job-one')
        b = self.configure(job_id='job-two')
        with patch.object(opencode, 'ROOT', self.root):
            env_a = opencode.environment(a)
            env_b = opencode.environment(b)
        self.assertNotEqual(env_a['DECEPTICON_MCP_TOKEN'], env_b['DECEPTICON_MCP_TOKEN'])
        self.assertNotEqual(env_a['XDG_DATA_HOME'], env_b['XDG_DATA_HOME'])
        self.assertEqual(env_a['BB_JOB_ID'], a.id)
        self.assertTrue(env_a['OPENCODE_CONFIG'].startswith(str(a.directory)))


if __name__ == '__main__':
    unittest.main()
