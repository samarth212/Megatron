"""Panel HTTP → make → CLI → real local Temporal, with fake agent activities."""
import asyncio
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request,urlopen
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
import jobs,panel
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker
from orchestration.models import LaunchRequest,LaunchResult,RunSnapshot,StopResult,TASK_QUEUE,workflow_id
from orchestration.workflows import LaunchEngagement,RunEngagement


class PanelFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_panel_starts_two_jobs_reads_status_and_stops_only_one(self):
        env=await WorkflowEnvironment.start_local(download_dest_dir=str(ROOT/'.local/temporal-test-bin'))
        complete_two=asyncio.Event();launches=[];stops=[]
        handles={}
        @activity.defn(name='launch_decepticon')
        async def launch(request:LaunchRequest)->LaunchResult:
            launches.append(request.job_id)
            result=LaunchResult(request.job_id,workflow_id(request.job_id),str(uuid4()),str(uuid4()))
            handles[request.job_id]=result;return result
        @activity.defn(name='poll_decepticon')
        async def poll(saved:LaunchResult)->RunSnapshot:
            self.assertEqual(saved,handles[saved.job_id])
            if saved.job_id=='job-two':
                await complete_two.wait()
                return RunSnapshot('success','b'*64,['job-two/report/draft.md'],['job-two/findings/FIND-001.md'],completion_disposition='goal_met')
            return RunSnapshot('running','a'*64)
        @activity.defn(name='stop_decepticon')
        async def stop(saved:LaunchResult)->StopResult:
            self.assertEqual(saved,handles[saved.job_id]);stops.append(saved.job_id);return StopResult(True)
        server=None;thread=None
        try:
            with tempfile.TemporaryDirectory() as directory,ExitStack() as stack:
                root=Path(directory)
                for name in ['scripts','orchestration']:
                    shutil.copytree(ROOT/name,root/name,ignore=shutil.ignore_patterns('__pycache__'))
                shutil.copyfile(ROOT/'Makefile',root/'Makefile')
                (root/'.local').mkdir()
                (root/'.local/temporal-venv').symlink_to(ROOT/'.local/temporal-venv',target_is_directory=True)
                one,two=[jobs.create(root,'local-lab',name) for name in ['job-one','job-two']];jobs.activate(two)
                for key,value in {'ROOT':root,'LOCAL':root/'.local','JOBS':root/'.local/panel/jobs','CURRENT_JOB':None}.items():
                    stack.enter_context(patch.object(panel,key,value))
                for function in ['worker_status','compose_ps','agent_activity']:
                    stack.enter_context(patch.object(panel,function,return_value={}))
                stack.enter_context(patch.dict(os.environ,{'MEGATRON_TEMPORAL_ADDRESS':env.client.service_client.config.target_host}))
                server=ThreadingHTTPServer(('127.0.0.1',0),panel.Handler);server.token='offline-panel-fixture'
                thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
                base='http://127.0.0.1:'+str(server.server_address[1])
                def request(path,payload=None,authenticated=True):
                    headers={'X-Panel-Token':server.token} if authenticated else {}
                    if payload is not None:headers['Content-Type']='application/json'
                    req=Request(base+path,data=json.dumps(payload).encode() if payload is not None else None,headers=headers)
                    with urlopen(req,timeout=20) as response:return json.load(response)
                async def status(job):return await asyncio.to_thread(request,'/api/status?job='+job)
                async def until(check,timeout=15):
                    async def run():
                        while True:
                            result=await check()
                            if result:return result
                            await asyncio.sleep(.03)
                    return await asyncio.wait_for(run(),timeout)
                async with Worker(env.client,task_queue=TASK_QUEUE,workflows=[LaunchEngagement,RunEngagement],activities=[launch,poll,stop]):
                    for job in [one,two]:
                        response=await asyncio.to_thread(request,'/api/action',{'action':'start','program':'local-lab','job_id':job.id})
                        self.assertEqual(response['job_id'],job.id)
                        async def submitted(job=job):
                            state=await status(job.id)
                            return state if state.get('job',{}).get('status')=='done' else None
                        state=await until(submitted)
                        self.assertEqual(state['job']['returncode'],0,state['job']['tail'])
                    async def both_started():return len(launches)==2
                    await until(both_started)
                    async def first_waiting():
                        state=await status(one.id);return state if state['workflow'].get('phase')=='waiting' else None
                    await until(first_waiting)
                    response=await asyncio.to_thread(request,'/api/action',{'action':'stop','program':'local-lab','job_id':one.id})
                    self.assertEqual(response['job_id'],one.id)
                    async def first_stopped():
                        state=await status(one.id);return state if state['workflow'].get('phase')=='cancelled' else None
                    state=await until(first_stopped)
                    self.assertTrue(state['workflow']['stop_confirmed']);self.assertEqual(stops,['job-one'])
                    other=await status(two.id)
                    self.assertEqual(other['workflow']['phase'],'checking')
                    self.assertEqual(other['workflow']['thread_id'],handles['job-two'].thread_id)
                    complete_two.set()
                    async def second_done():
                        state=await status(two.id);return state if state['workflow'].get('phase')=='ready_for_review' else None
                    final=await until(second_done)
                    self.assertEqual(final['workflow']['reports'],['job-two/report/draft.md'])
                    self.assertCountEqual(launches,['job-one','job-two']);self.assertEqual(stops,['job-one'])
                    self.assertEqual(json.loads((one.supervisor/'temporal-submission.json').read_text())['job_id'],one.id)
                    self.assertFalse((root/'.local/secrets/provider.json').exists())
                # Background panel command processes finished before temporary files are removed.
        finally:
            complete_two.set()
            if server:
                await asyncio.to_thread(server.shutdown);server.server_close()
            if thread:thread.join(timeout=5)
            await env.shutdown()
