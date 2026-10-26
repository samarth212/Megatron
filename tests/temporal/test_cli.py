"""CLI contracts with a mocked local Temporal client; no remote services."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock,Mock,patch

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
import jobs
import temporal_jobs
from orchestration.models import EngagementRequest,EngagementResult,workflow_id
from orchestration.workflows import RunEngagement
from temporalio.common import WorkflowIDReusePolicy


class CliTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_status_stop_and_result_use_only_explicit_job(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            one=jobs.create(root,'local-lab','job-one');two=jobs.create(root,'local-lab','job-two');jobs.activate(two)
            handle=types.SimpleNamespace(id=workflow_id(one.id),signal=AsyncMock(),describe=AsyncMock(return_value=types.SimpleNamespace(status=types.SimpleNamespace(name='RUNNING'))),
                query=AsyncMock(return_value={'phase':'waiting'}),
                result=AsyncMock(return_value=EngagementResult(one.id,workflow_id(one.id),'thread','run',status='ready_for_review')))
            client=types.SimpleNamespace(start_workflow=AsyncMock(return_value=handle),get_workflow_handle=Mock(return_value=handle))
            with patch.object(temporal_jobs,'ROOT',root),patch('temporalio.client.Client.connect',AsyncMock(return_value=client)) as connect:
                for action in ['start','status','stop','result']:
                    with contextlib.redirect_stdout(io.StringIO()) as output:
                        await temporal_jobs.main(types.SimpleNamespace(action=action,job=one.id))
                    self.assertEqual(json.loads(output.getvalue())['job_id'],one.id)
                self.assertTrue(all(call.args==('127.0.0.1:7233',) for call in connect.call_args_list))
            args,kwargs=client.start_workflow.call_args
            self.assertEqual(args,(RunEngagement.run,EngagementRequest(one.id)))
            self.assertEqual(kwargs['id'],workflow_id(one.id))
            self.assertEqual(kwargs['id_reuse_policy'],WorkflowIDReusePolicy.REJECT_DUPLICATE)
            self.assertEqual(handle.signal.await_args.args,(RunEngagement.request_stop,))
            self.assertTrue(all(call.args==(workflow_id(one.id),) for call in client.get_workflow_handle.call_args_list))

    async def test_result_reader_accepts_older_launch_only_results(self):
        from temporalio.converter import DataConverter
        from orchestration.models import LaunchResult
        legacy=LaunchResult('job-one',workflow_id('job-one'),'thread','run')
        converter=DataConverter.default
        encoded=await converter.encode([legacy])
        result=(await converter.decode(encoded,[EngagementResult]))[0]
        self.assertEqual(result.status,'launched')
        self.assertEqual(result.thread_id,'thread')
        self.assertEqual(result.reports,[])
