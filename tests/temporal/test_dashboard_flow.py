"""React's HTTP contract → shared launcher → real local Temporal → saved review.

Agent activities and infrastructure preparation are synthetic. No target/model traffic.
"""
import asyncio
from dataclasses import asdict
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'));sys.path.insert(0,str(ROOT/'tests'))
import jobs,panel
from dashboard.api import DashboardAPI
from dashboard import catalog
from launch_fixture import provision
from launch_policy import validate
from start import launch as shared_launch
from test_start import FakeActions
from test_dashboard import report_fixture
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker, Replayer
from orchestration.models import LaunchRequest,LaunchResult,RunSnapshot,StopResult,EngagementRequest,workflow_id
from orchestration.workflows import RunEngagement


class DashboardFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_http_launches_finalize_review_and_stop_independently(self):
        env=await WorkflowEnvironment.start_local(download_dest_dir=str(ROOT/'.local/temporal-test-bin'))
        loop=asyncio.get_running_loop();complete=set();launched=[];stopped=[]
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);provision(root)
            @activity.defn(name='launch_decepticon')
            async def launch_activity(request:LaunchRequest)->LaunchResult:
                launched.append(request.job_id)
                return LaunchResult(request.job_id,workflow_id(request.job_id),str(uuid4()),str(uuid4()))
            @activity.defn(name='poll_decepticon')
            async def poll(handles:LaunchResult)->RunSnapshot:
                if handles.job_id in complete:
                    report_fixture(jobs.load(root,handles.job_id))
                    return RunSnapshot('success','b'*64,['report/security-assessment-report.md'],[],completion_disposition='scope_complete')
                return RunSnapshot('running','a'*64)
            @activity.defn(name='stop_decepticon')
            async def stop_activity(handles:LaunchResult)->StopResult:
                stopped.append(handles.job_id);return StopResult(True)
            def sync(coroutine):return asyncio.run_coroutine_threadsafe(coroutine,loop).result(timeout=10)
            class Actions(FakeActions):
                def submit(self):
                    sync(env.client.start_workflow(RunEngagement.run,EngagementRequest(self.job.id,1,30,60),
                        id=workflow_id(self.job.id),task_queue='dashboard-offline'))
                    return {'status':'submitted'}
            def spawn(arguments,**kwargs):
                value=lambda flag:arguments[arguments.index(flag)+1]
                shared_launch(root,program='fixture',approved=True,request_id=value('--request-id'),
                    policy_sha256=value('--policy-sha256'),emit=lambda _:None,actions_factory=Actions)
                return SimpleNamespace(pid=None)
            async def state(job):
                handle=env.client.get_workflow_handle(workflow_id(job.id),result_type=__import__('orchestration.models',fromlist=['EngagementResult']).EngagementResult)
                description=await handle.describe()
                if description.status.name=='RUNNING':return await handle.query(RunEngagement.status)
                result=await handle.result();return {**asdict(result),'phase':result.status}
            async def signal_stop(job):
                await env.client.get_workflow_handle(workflow_id(job.id)).signal(RunEngagement.request_stop)
                return 200,{'job_id':job.id,'status':'stop_requested'}
            api=DashboardAPI(root,lambda job:sync(state(job)),lambda job:sync(signal_stop(job)),spawn)
            server=ThreadingHTTPServer(('127.0.0.1',0),panel.Handler);server.token='dashboard-temporal-fixture';server.dashboard=api
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            base=f'http://127.0.0.1:{server.server_address[1]}'
            def request(path,payload=None):
                headers={'X-Panel-Token':server.token,'Content-Type':'application/json'}
                req=Request(base+'/api/dashboard'+path,data=json.dumps(payload).encode() if payload is not None else None,headers=headers)
                with urlopen(req,timeout=15) as response:return json.load(response)
            async def http(path,payload=None):return await asyncio.to_thread(request,path,payload)
            async def until(job,phase):
                async def wait():
                    while True:
                        current=await http('/jobs/'+job)
                        if current['phase']==phase:return current
                        api.jobs.cache.pop(job,None);await asyncio.sleep(.1)
                return await asyncio.wait_for(wait(),15)
            try:
                with patch.dict(catalog.TARGETS,{'seedmoney':{'id':'seedmoney','name':'SeedMoney','program':'fixture'}},clear=True):
                    async with Worker(env.client,task_queue='dashboard-offline',workflows=[RunEngagement],activities=[launch_activity,poll,stop_activity]):
                        policy=validate(root,'fixture')['fingerprint']
                        payload={'request_id':'dashboard-one','target':'seedmoney','approved':True,'policy':policy}
                        first=await http('/launches',payload);duplicate=await http('/launches',payload)
                        second=await http('/launches',{**payload,'request_id':'dashboard-two'})
                        self.assertEqual(first['job_id'],duplicate['job_id']);self.assertNotEqual(first['job_id'],second['job_id'])
                        await until(first['job_id'],'waiting');await until(second['job_id'],'waiting')
                        complete.add(first['job_id']);await until(first['job_id'],'completed_scope')
                        data=await http('/jobs/'+first['job_id']+'/reports');report=data['report']
                        review=await http('/jobs/'+first['job_id']+'/reviews',{'decision':'approved','notes':'Offline fixture only.',
                            'report_id':report['id'],'revision':report['revision'],'sha256':report['sha256']})
                        self.assertEqual(review['decision'],'approved')
                        await http('/jobs/'+second['job_id']+'/stop',{'job_id':second['job_id'],'workflow_id':workflow_id(second['job_id'])});await until(second['job_id'],'cancelled')
                        self.assertEqual(stopped,[second['job_id']]);self.assertCountEqual(launched,[first['job_id'],second['job_id']])
                        handle=env.client.get_workflow_handle(workflow_id(first['job_id']))
                        history=await handle.fetch_history()
                    await Replayer(workflows=[RunEngagement]).replay_workflow(history)
            finally:
                await asyncio.to_thread(server.shutdown);server.server_close();thread.join(timeout=3)
                await env.shutdown()
