"""Disposable browser fixture. Real HTTP + launcher; synthetic agent execution."""
from http.server import ThreadingHTTPServer
from pathlib import Path
import json
import shutil
import sys
import tempfile
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'));sys.path.insert(0, str(ROOT/'tests'))
import jobs
import panel
from dashboard.api import DashboardAPI
from launch_fixture import provision
from start import launch
from test_start import FakeActions
from test_dashboard import report_fixture


def run():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory); provision(root)
        (root/'programs/fixture').rename(root/'programs/seedmoney-readonly')
        (root/'.local/launch-profiles/fixture.json').rename(root/'.local/launch-profiles/seedmoney-readonly.json')
        shutil.copytree(ROOT/'frontend/dist', root/'frontend/dist')
        panel.ROOT = root
        states = {}
        def advance(job):
            stage = states.get(job.id, 'investigating')
            next_stage = {'investigating':'verifying','verifying':'reporting','reporting':'review'}.get(stage, stage)
            states[job.id] = next_stage
            rows = [{'id':'scope','workflow_stage':'scope','status':'completed'},
                {'id':'investigate','workflow_stage':'validate','status':'completed' if next_stage != 'investigating' else 'in-progress'}]
            if next_stage in {'verifying','reporting','review'}:
                rows += [{'id':'verify','workflow_stage':'verify','status':'completed' if next_stage != 'verifying' else 'pending'},
                    {'id':'report','workflow_stage':'report','status':'completed' if next_stage == 'review' else 'pending'}]
            jobs.atomic_json(job.workspace/'plan/opplan.json', {'objectives':rows})
            if next_stage == 'review': report_fixture(job)
            api.jobs.cache.pop(job.id, None)
        class Actions(FakeActions):
            def configure(self):
                jobs.atomic_json(self.job.directory/'gateway/config.json',self.settings['profile']['limits'])
                jobs.atomic_json(self.job.directory/'gateway/state/model-counts.json',{'forwarded':9})
                jobs.atomic_json(self.job.directory/'gateway/state/target-counts.json',{'forwarded':3,'donor_reads':1})
                jobs.atomic_json(self.job.workspace/'plan/opplan.json',{'objectives':[{'id':'investigate','workflow_stage':'validate','status':'in-progress'}]})
            def submit(self): states[self.job.id]='investigating'; return {'status':'submitted'}
        def spawn(arguments, **kwargs):
            value = lambda key: arguments[arguments.index(key)+1]
            launch(root,program=value('--program'),approved=True,request_id=value('--request-id'),
                policy_sha256=value('--policy-sha256'),actions_factory=Actions,emit=lambda _:None)
            return SimpleNamespace(pid=None)
        def workflow(job):
            return {'job_id':job.id,'phase': 'ready_for_review' if states.get(job.id)=='review' else 'cancelled' if states.get(job.id)=='stopped' else 'waiting'}
        def stop(job): states[job.id]='stopped'; return 200, {}
        api = DashboardAPI(root, workflow, stop, spawn)
        class Handler(panel.Handler):
            def do_GET(self):
                if self.path == '/health': self._send(200, '{}'); return
                return super().do_GET()
            def do_POST(self):
                if self.path == '/test/advance' and self._authed():
                    length = int(self.headers['Content-Length']); data=json.loads(self.rfile.read(length))
                    advance(api.jobs.job(data['job_id'])); self._send(200, '{}'); return
                return super().do_POST()
        server=ThreadingHTTPServer(('127.0.0.1',9089),Handler)
        server.token='offline-browser-fixture';server.dashboard=api
        try:server.serve_forever()
        finally:server.server_close()


if __name__ == '__main__':run()
