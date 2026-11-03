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

SOURCE = Path(__file__).resolve().parents[1]


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ['lab/scope.md']:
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
            self.assertFalse((job.supervisor/'opencode.json').exists())
        keys = [json.loads((j.secrets/'runtime.json').read_text())['LITELLM_MASTER_KEY'] for j in [a,b]]
        self.assertNotEqual(*keys)
        self.assertEqual(jobs.selected(self.root), b)
        self.assertFalse((self.root / '.local/engagement').exists())

    def test_default_reconfigure_preserves_selected_job_and_scope(self):
        a = self.configure(job_id='job-one')
        scope = (a.workspace / 'plan/roe.json').read_bytes()
        self.assertEqual(self.configure(), a)
        self.assertEqual((a.workspace / 'plan/roe.json').read_bytes(), scope)
        self.assertNotEqual(self.configure(new_job=True).id, a.id)

    def test_explicit_provider_is_snapshotted_without_changing_global_default(self):
        job = jobs.create(self.root, 'local-lab', 'model-job')
        original = (self.root / '.local/secrets/provider.json').read_bytes()
        provider = {'base_url': 'https://fixture.invalid/v1', 'model': 'selected-glm', 'api_key': 'synthetic-key'}
        with contextlib.redirect_stdout(io.StringIO()):
            configure.configure_job(job, provider=provider)
        self.assertEqual(json.loads((job.secrets / 'provider.json').read_text()), provider)
        self.assertEqual((self.root / '.local/secrets/provider.json').read_bytes(), original)
        self.assertIn("CUSTOM_OPENAI_MODEL='selected-glm'", job.stack_env.read_text())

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
        env_a,env_b=jobs.deployment_environment(a),jobs.deployment_environment(b)
        self.assertEqual(env_a['CUSTOM_OPENAI_API_KEY'],'test-only')
        self.assertEqual(env_b['CUSTOM_OPENAI_API_KEY'],'other-test-only')
        self.assertNotEqual(env_a['DECEPTICON_MODEL'],env_b['DECEPTICON_MODEL'])

    def test_submitted_job_cannot_be_reconfigured(self):
        a=self.configure(job_id='job-one')
        jobs.atomic_json(a.supervisor/'temporal-submission.json',{'job_id':a.id})
        with self.assertRaisesRegex(ValueError,'Temporal submission'):self.configure(job_id=a.id)

    def test_no_outer_model_configuration_is_generated(self):
        a=self.configure(job_id='job-one')
        self.assertFalse((a.supervisor/'opencode.json').exists())
        self.assertFalse((a.supervisor/'instructions.compiled.md').exists())
        self.assertNotIn('DECEPTICON_MCP_TOKEN',jobs.deployment_environment(a))


if __name__ == '__main__':
    unittest.main()
