from temporalio import activity
from temporalio.exceptions import ApplicationError
from orchestration.launcher import Launcher, LaunchBlocked
from orchestration.models import LaunchRequest, LaunchResult, workflow_id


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
