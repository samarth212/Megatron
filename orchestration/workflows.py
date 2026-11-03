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


with workflow.unsafe.imports_passed_through():
    from orchestration.models import EngagementRequest, EngagementResult, RunSnapshot, StopResult
from temporalio.exceptions import ActivityError


@workflow.defn
class RunEngagement:
    """Launch once, then poll with durable timers until review or a clear stop."""
    def __init__(self):
        self.phase='queued'
        self.handles=None
        self.stop_requested=False

    @workflow.signal
    def request_stop(self):
        self.stop_requested=True

    @workflow.query
    def status(self) -> dict:
        return {'phase':self.phase,'stop_requested':self.stop_requested,
            'thread_id':self.handles.thread_id if self.handles else None,
            'run_id':self.handles.run_id if self.handles else None}

    def _result(self,status,reason,*,reports=None,findings=None,stop_confirmed=None):
        self.phase=status
        handles=self.handles
        return EngagementResult(handles.job_id,handles.workflow_id,handles.thread_id,handles.run_id,
            status,reason,reports or [],findings or [],stop_confirmed)

    async def _stop(self,status,reason):
        self.phase='stopping'
        verified_stop=workflow.patched('verify-job-runtime-stop-v1')
        try:
            result=await workflow.execute_activity('stop_decepticon',self.handles,result_type=StopResult,
                start_to_close_timeout=timedelta(seconds=120 if verified_stop else 30),
                schedule_to_close_timeout=timedelta(seconds=360 if verified_stop else 90),
                retry_policy=RetryPolicy(maximum_attempts=3))
            confirmed=result.stopped
        except ActivityError:
            confirmed=False
        if not confirmed:
            return self._result('needs_attention',reason+'; could not confirm the saved run stopped',stop_confirmed=False)
        return self._result(status,reason,stop_confirmed=True)

    @workflow.run
    async def run(self,request: EngagementRequest) -> EngagementResult:
        try:
            identity=workflow_id(request.job_id)
        except ValueError:
            raise ApplicationError('Invalid job identity',non_retryable=True) from None
        if workflow.info().workflow_id!=identity:
            raise ApplicationError('Workflow identity does not match the job',non_retryable=True)
        if any(type(value) is not int for value in (request.poll_seconds,request.stall_seconds,request.max_seconds)) or not (
                1<=request.poll_seconds<=60 and request.poll_seconds<=request.stall_seconds<=request.max_seconds<=86400):
            raise ApplicationError('Invalid monitoring time limits',non_retryable=True)
        self.phase='launching'
        self.handles=await workflow.execute_activity('launch_decepticon',LaunchRequest(request.job_id),result_type=LaunchResult,
            start_to_close_timeout=timedelta(minutes=3),schedule_to_close_timeout=timedelta(minutes=4),
            retry_policy=RetryPolicy(maximum_attempts=1))
        if self.handles.job_id!=request.job_id or self.handles.workflow_id!=identity:
            raise ApplicationError('Launch returned foreign job handles',non_retryable=True)
        started=last_progress=workflow.now()
        fingerprint=None
        while True:
            if self.stop_requested:
                return await self._stop('cancelled','Operator requested stop')
            if (workflow.now()-started).total_seconds()>=request.max_seconds:
                return await self._stop('timed_out','Investigation exceeded its monitoring time limit')
            self.phase='checking'
            try:
                snapshot=await workflow.execute_activity('poll_decepticon',self.handles,result_type=RunSnapshot,
                    start_to_close_timeout=timedelta(seconds=30),schedule_to_close_timeout=timedelta(seconds=90),
                    retry_policy=RetryPolicy(maximum_attempts=3))
            except ActivityError as exc:
                cause=exc.cause
                reason=cause.message if isinstance(cause,ApplicationError) and cause.type=='MonitorBlocked' else 'Could not monitor the saved run'
                return await self._stop('needs_attention',reason)
            if snapshot.status=='success':
                if workflow.patched('native-completion-receipt-v1'):
                    if snapshot.completion_disposition == 'scope_complete' and snapshot.reports:
                        return self._result('completed_scope',
                            'Bounded scope completed; no verified High/Critical goal claimed. Review report caveats.',
                            reports=snapshot.reports,findings=snapshot.findings)
                    if snapshot.completion_disposition != 'goal_met':
                        return await self._stop('needs_attention',
                            'Run finished without a matching native finalization receipt')
                if snapshot.reports and snapshot.findings:
                    return self._result('ready_for_review','Saved report and finding markers are ready for human review',
                        reports=snapshot.reports,findings=snapshot.findings)
                if workflow.patched('contain-terminal-runtime-v1'):
                    return await self._stop('needs_attention','Run finished without a saved report and verified finding markers')
                return self._result('needs_attention','Run finished without a saved report and verified finding markers')
            if snapshot.status in ('error','timeout','interrupted'):
                if workflow.patched('contain-terminal-runtime-v1'):
                    return await self._stop('failed' if snapshot.status=='error' else snapshot.status,
                        snapshot.failure_reason or 'Decepticon run ended with status '+snapshot.status)
                return self._result('failed' if snapshot.status=='error' else snapshot.status,
                    snapshot.failure_reason or 'Decepticon run ended with status '+snapshot.status,stop_confirmed=True)
            if snapshot.status not in ('pending','running'):
                return await self._stop('needs_attention','Unrecognized Decepticon run status')
            if snapshot.progress!=fingerprint:
                fingerprint=snapshot.progress
                last_progress=workflow.now()
            remaining=request.stall_seconds-(workflow.now()-last_progress).total_seconds()
            if remaining<=0:
                return await self._stop('stalled','No observable message or task progress within the stall limit')
            remaining_total=request.max_seconds-(workflow.now()-started).total_seconds()
            if remaining_total<=0:
                continue
            self.phase='waiting'
            try:
                await workflow.wait_condition(lambda:self.stop_requested,
                    timeout=timedelta(seconds=min(request.poll_seconds,remaining,remaining_total)))
            except TimeoutError:
                pass
