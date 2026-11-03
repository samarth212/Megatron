import contextlib
import io
import json
from pathlib import Path
import sys
import subprocess
import signal
import time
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

    def test_sigterm_records_interruption_and_runs_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);provision(root)
            source=Path(__file__).resolve().parents[1]
            code='''import sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[1]+'/scripts')
sys.path.insert(0,sys.argv[1]+'/tests')
import start
from test_start import FakeActions
root=Path(sys.argv[2])
class WaitingActions(FakeActions):
    def preflight(self):
        (root/'ready').write_text('ready')
        time.sleep(60)
    def cleanup(self):
        (root/'cleaned').write_text('cleaned')
original=start.launch
start.launch=lambda root,**kwargs: original(root,actions_factory=WaitingActions,**kwargs)
start.ROOT=root
sys.argv=['start','--program','fixture','--approve','--request-id','signal-request']
raise SystemExit(start.main())
'''
            process=subprocess.Popen([sys.executable,'-c',code,str(source),str(root)],
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:
                until=time.monotonic()+5
                while not (root/'ready').exists() and process.poll() is None and time.monotonic()<until:
                    time.sleep(.01)
                self.assertTrue((root/'ready').exists())
                process.send_signal(signal.SIGTERM)
                process.communicate(timeout=5)
                self.assertEqual(process.returncode,130)
                self.assertTrue((root/'cleaned').exists())
                saved=json.loads((root/'.local/launches/signal-request/result.json').read_text())
                self.assertEqual(saved['code'],'LAUNCH_INTERRUPTED')
                self.assertEqual(saved['cleanup'],'job_stack_stopped')
            finally:
                if process.poll() is None:process.kill()
                process.communicate()
