"""Exercise real CLI entry points in a temporary checkout, without services."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]


class JobCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='megatron jobs ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for directory in ['scripts', 'lab']:
            shutil.copytree(SOURCE / directory, self.root / directory,
                            ignore=shutil.ignore_patterns('__pycache__'))
        secrets = self.root / '.local/secrets'
        secrets.mkdir(parents=True)
        (secrets / 'provider.json').write_text(json.dumps({
            'base_url':'https://provider.invalid/v1', 'api_key':'test-only', 'model':'fixture',
        }))
        self.env = os.environ.copy()
        self.env.pop('BB_JOB_ID', None)
        self.env['PYTHONDONTWRITEBYTECODE'] = '1'

    def run_cli(self, script, *args):
        result = subprocess.run([sys.executable, 'scripts/' + script, *args], cwd=self.root,
                                env=self.env, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_configure_two_jobs_preserves_scope_and_provider_separation(self):
        self.run_cli('configure.py','--job','lab-one','--program','local-lab')
        one=self.root/'.local/jobs/lab-one'
        original=(one/'engagement/plan/roe.json').read_bytes()
        self.run_cli('configure.py','--job','lab-two','--program','local-lab')
        two=self.root/'.local/jobs/lab-two'
        self.assertEqual((one/'engagement/plan/roe.json').read_bytes(),original)
        self.assertNotEqual((one/'secrets/runtime.json').read_bytes(),(two/'secrets/runtime.json').read_bytes())
        self.assertFalse((one/'supervisor/opencode.json').exists())
        self.assertFalse((two/'supervisor/opencode.json').exists())
        self.assertFalse((self.root/'.local/engagement').exists())

    def test_live_job_approval_is_bound_to_the_selected_scope(self):
        directory = self.root / 'programs/test-program'
        directory.mkdir(parents=True)
        (directory / 'scope.md').write_text('Documentation fixture only. No testing authorization.')
        (directory / 'program.json').write_text(json.dumps({
            'kind':'vdp', 'authorization':'synthetic test fixture',
            'targets':['example.invalid'], 'window':{'start':'2026-01-01','end':'2099-01-01'},
        }))
        self.run_cli('configure.py', '--job', 'live-one', '--program', 'test-program')
        self.run_cli('configure.py', '--job', 'live-two', '--program', 'test-program')
        one = self.root / '.local/jobs/live-one/engagement'
        two = self.root / '.local/jobs/live-two/engagement'
        self.assertTrue((one / '.red-approved').is_dir())
        self.assertFalse((one / '.red-approved/approved').exists())
        self.run_cli('approve.py', '--job', 'live-one')
        self.assertTrue((one / '.red-approved/approved').is_file())
        self.assertTrue((two / '.red-approved').is_dir())
        self.assertFalse((two / '.red-approved/approved').exists())
        # Changing a different job never invalidates this approval.
        self.run_cli('configure.py', '--job', 'live-two')
        self.assertTrue((one / '.red-approved/approved').is_file())
        self.run_cli('configure.py', '--job', 'live-one')
        self.assertTrue((one / '.red-approved').is_dir())
        self.assertFalse((one / '.red-approved/approved').exists())


if __name__ == '__main__':
    unittest.main()
