import contextlib
import io
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import start
from launch_fixture import provision


class StartCliTests(unittest.TestCase):
    def test_launcher_can_be_imported_by_a_future_frontend_without_running(self):
        root=Path(__file__).resolve().parents[1]
        out=subprocess.run([sys.executable,'-c','from scripts.start import launch; print(callable(launch))'],
            cwd=root,capture_output=True,text=True,check=True)
        self.assertEqual(out.stdout.strip(),'True')

    def test_check_does_not_launch_or_start_services(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);provision(root)
            with patch.object(start,'ROOT',root),patch.object(sys,'argv',['start','--program','fixture','--check']),patch.object(start,'launch') as launch,contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(start.main(),0)
            self.assertEqual(json.loads(out.getvalue())['status'],'policy_valid')
            launch.assert_not_called()
            self.assertFalse((root/'.local/jobs').exists())

    def test_expired_policy_has_structured_error_and_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);program,_=provision(root)
            program['window']={'start':'2000-01-01','end':'2000-01-02'}
            (root/'programs/fixture/program.json').write_text(json.dumps(program))
            with patch.object(start,'ROOT',root),patch.object(sys,'argv',['start','--program','fixture','--check']),contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(start.main(),1)
            result=json.loads(err.getvalue())
            self.assertEqual(result['code'],'AUTHORIZATION_WINDOW')
