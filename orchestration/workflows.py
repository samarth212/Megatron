"""Workflow code does no network, filesystem, or agent work itself."""
from datetime import timedelta
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from orchestration.models import LaunchRequest, LaunchResult, workflow_id


@workflow.defn
class LaunchEngagement:
    @workflow.run
    async def run(self, request: LaunchRequest) -> LaunchResult:
        try:
            identity = workflow_id(request.job_id)
        except ValueError:
            raise ApplicationError('Invalid job identity', non_retryable=True) from None
        if workflow.info().workflow_id != identity:
            raise ApplicationError('Workflow identity does not match the job', non_retryable=True)
        return await workflow.execute_activity(
            'launch_decepticon', request, result_type=LaunchResult,
            start_to_close_timeout=timedelta(minutes=3),
            schedule_to_close_timeout=timedelta(minutes=4),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )
