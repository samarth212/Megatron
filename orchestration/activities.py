from temporalio import activity
from temporalio.exceptions import ApplicationError
from orchestration.launcher import Launcher, LaunchBlocked
from orchestration.models import LaunchRequest, LaunchResult, RunSnapshot, StopResult, workflow_id


class LaunchActivities:
    def __init__(self, root):
        self.launcher = Launcher(root)

    @activity.defn(name='launch_decepticon')
    def launch(self, request: LaunchRequest) -> LaunchResult:
        if activity.info().workflow_id != workflow_id(request.job_id):
            raise ApplicationError('Workflow identity does not match the job', non_retryable=True)
        try:
            return self.launcher.launch(request.job_id)
        except LaunchBlocked as exc:
            raise ApplicationError(str(exc), type='LaunchBlocked', non_retryable=True) from None
        except Exception:
            raise ApplicationError('Launch failed; inspect local job state', non_retryable=True) from None


class MonitorActivities:
    def __init__(self, root):
        from orchestration.monitor import Monitor
        self.monitor=Monitor(root)

    def _check(self, handles):
        if activity.info().workflow_id!=handles.workflow_id or handles.workflow_id!=workflow_id(handles.job_id):
            raise ApplicationError('Workflow identity does not match the job',non_retryable=True)

    @activity.defn(name='poll_decepticon')
    def poll(self, handles: LaunchResult) -> RunSnapshot:
        self._check(handles)
        return self._call(self.monitor.poll,handles)

    @activity.defn(name='stop_decepticon')
    def stop(self, handles: LaunchResult) -> StopResult:
        self._check(handles)
        return self._call(self.monitor.stop,handles)

    @staticmethod
    def _call(function,handles):
        from orchestration.monitor import MonitorBlocked
        try:
            return function(handles)
        except MonitorBlocked as exc:
            raise ApplicationError(str(exc),type='MonitorBlocked',non_retryable=True) from None
        except Exception:
            raise ApplicationError('Cannot reach the saved Decepticon run',type='MonitorUnavailable') from None
