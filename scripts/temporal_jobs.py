#!/usr/bin/env python3
"""Run the optional local Temporal job worker or submit one named job."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['worker','start','result','status','stop'])
    parser.add_argument('--job')
    args = parser.parse_args()
    if args.action != 'worker' and not args.job: parser.error('--job is required')
    return args


async def main(args):
    from temporalio.client import Client
    from temporalio.common import WorkflowIDReusePolicy
    from temporalio.exceptions import WorkflowAlreadyStartedError
    from temporalio.worker import Worker
    from orchestration.models import EngagementRequest, EngagementResult, TASK_QUEUE, workflow_id
    from orchestration.workflows import LaunchEngagement, RunEngagement
    import jobs

    if args.action != 'worker':
        jobs.load(ROOT,args.job)  # Validate locally before contacting Temporal.
    # Local-only worker: do not send job metadata to Temporal Cloud.
    client = await Client.connect('127.0.0.1:7233')
    if args.action == 'worker':
        from orchestration.activities import LaunchActivities, MonitorActivities
        activities = LaunchActivities(ROOT)
        monitor = MonitorActivities(ROOT)
        with ThreadPoolExecutor(max_workers=4) as executor:
            async with Worker(client,task_queue=TASK_QUEUE,workflows=[LaunchEngagement,RunEngagement],
                    activities=[activities.launch,monitor.poll,monitor.stop],activity_executor=executor,
                    max_concurrent_activities=4):
                await asyncio.Event().wait()
        return
    identity = workflow_id(args.job)
    if args.action == 'start':
        try:
            handle = await client.start_workflow(RunEngagement.run,EngagementRequest(args.job),
                id=identity,task_queue=TASK_QUEUE,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE)
            print(json.dumps({'job_id':args.job,'workflow_id':handle.id,'status':'submitted'}))
        except WorkflowAlreadyStartedError:
            print(json.dumps({'job_id':args.job,'workflow_id':identity,'status':'already_submitted'}))
    elif args.action == 'stop':
        await client.get_workflow_handle(identity).signal(RunEngagement.request_stop)
        print(json.dumps({'job_id':args.job,'workflow_id':identity,'status':'stop_requested'}))
    elif args.action == 'status':
        state=await client.get_workflow_handle(identity).query(RunEngagement.status)
        print(json.dumps({'job_id':args.job,'workflow_id':identity,**state}))
    else:
        result = await client.get_workflow_handle(identity,result_type=EngagementResult).result()
        print(json.dumps(asdict(result)))


if __name__ == '__main__':
    args = arguments()
    try: asyncio.run(main(args))
    except KeyboardInterrupt: pass
