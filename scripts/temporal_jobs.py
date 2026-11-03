#!/usr/bin/env python3
"""Operate named jobs through the local Temporal service."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import sys
from datetime import timedelta

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def address():
    value=os.environ.get('MEGATRON_TEMPORAL_ADDRESS','127.0.0.1:7233')
    match=re.fullmatch(r'(?:127\.0\.0\.1|localhost):([0-9]{1,5})',value)
    if not match or not 1<=int(match[1])<=65535:raise ValueError('Temporal address must be localhost:port')
    return value


def arguments():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['worker','start','result','status','stop'])
    parser.add_argument('--job')
    parser.add_argument('--poll-seconds',type=int)
    parser.add_argument('--stall-seconds',type=int)
    parser.add_argument('--max-seconds',type=int)
    args=parser.parse_args()
    if args.action!='worker' and not args.job:parser.error('--job is required')
    if args.action!='start' and any(getattr(args,key) is not None for key in ('poll_seconds','stall_seconds','max_seconds')):
        parser.error('monitoring limits apply only to start')
    if args.action=='start':
        try: monitoring_limits(args)
        except ValueError as error: parser.error(str(error))
    return args


def monitoring_limits(args):
    values=tuple(getattr(args,key,None) if getattr(args,key,None) is not None else default
        for key,default in [('poll_seconds',15),('stall_seconds',900),('max_seconds',7200)])
    poll,stall,maximum=values
    if any(type(value) is not int for value in values) or not (1<=poll<=60 and poll<=stall<=maximum<=86400):
        raise ValueError('require 1 <= poll <= 60 and poll <= stall <= max <= 86400 seconds')
    return values


async def main(args):
    from temporalio.client import Client
    from temporalio.common import WorkflowIDReusePolicy
    from temporalio.exceptions import WorkflowAlreadyStartedError
    from temporalio.service import RPCError,RPCStatusCode
    from temporalio.worker import Worker
    from orchestration.models import EngagementRequest,EngagementResult,TASK_QUEUE,workflow_id
    from orchestration.workflows import LaunchEngagement,RunEngagement
    import jobs

    job=jobs.load(ROOT,args.job) if args.action!='worker' else None
    request=EngagementRequest(job.id,*monitoring_limits(args)) if args.action=='start' else None
    client=await asyncio.wait_for(Client.connect(address()),timeout=5)
    if args.action=='worker':
        from orchestration.activities import LaunchActivities,MonitorActivities
        from worker_version import worker_prefix
        launch,monitor=LaunchActivities(ROOT),MonitorActivities(ROOT)
        with ThreadPoolExecutor(max_workers=4) as executor:
            async with Worker(client,task_queue=TASK_QUEUE,workflows=[LaunchEngagement,RunEngagement],
                    activities=[launch.launch,monitor.poll,monitor.stop],activity_executor=executor,max_concurrent_activities=4,
                    identity=worker_prefix(ROOT)+str(os.getpid())):
                await asyncio.Event().wait()
        return
    identity=workflow_id(job.id)
    handle=client.get_workflow_handle(identity,result_type=EngagementResult)
    if args.action=='start':
        # Freeze configuration before submission, including the queued interval.
        # Release the local lock before RPC: the launch worker needs that lock.
        with jobs.lock(job,'controller',blocking=False):
            marker=job.supervisor/'temporal-submission.json'
            record={'job_id':job.id,'workflow_id':identity}
            if marker.exists() and json.loads(marker.read_text())!=record:
                raise ValueError('Saved submission belongs to another job')
            jobs.atomic_json(marker,record)
        try:
            handle=await client.start_workflow(RunEngagement.run,request,
                id=identity,task_queue=TASK_QUEUE,id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                rpc_timeout=timedelta(seconds=5))
            print(json.dumps({'job_id':job.id,'workflow_id':handle.id,'status':'submitted'}))
        except WorkflowAlreadyStartedError:
            print(json.dumps({'job_id':job.id,'workflow_id':identity,'status':'already_submitted'}))
        return
    try:
        if args.action=='stop':
            description=await handle.describe(rpc_timeout=timedelta(seconds=5))
            if description.status.name!='RUNNING':
                state={'status':'already_finished','phase':description.status.name.lower()}
            else:
                await handle.signal(RunEngagement.request_stop,rpc_timeout=timedelta(seconds=5))
                state={'status':'stop_requested'}
        elif args.action=='status':
            description=await handle.describe(rpc_timeout=timedelta(seconds=5))
            if description.status.name=='COMPLETED':
                result=await handle.result(rpc_timeout=timedelta(seconds=5))
                state={**asdict(result),'phase':result.status}
            elif description.status.name=='RUNNING':
                state=await handle.query(RunEngagement.status,rpc_timeout=timedelta(seconds=5))
            else:
                state={'phase':description.status.name.lower(),'reason':'Temporal workflow ended before a normal job result'}
        else:
            result=await handle.result()
            state=asdict(result)
        print(json.dumps({'job_id':job.id,'workflow_id':identity,**state}))
    except RPCError as exc:
        if exc.status!=RPCStatusCode.NOT_FOUND:raise
        print(json.dumps({'job_id':job.id,'workflow_id':identity,'phase':'not_started','status':'not_started'}))


if __name__=='__main__':
    args=arguments()
    try:asyncio.run(main(args))
    except KeyboardInterrupt:pass
    except Exception:
        print(json.dumps({'error':'Temporal action failed; check the local service, worker, and job configuration'}),file=sys.stderr)
        raise SystemExit(1)
