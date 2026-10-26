from dataclasses import dataclass
import re

TASK_QUEUE = 'megatron-launch'


@dataclass(frozen=True)
class LaunchRequest:
    job_id: str


@dataclass(frozen=True)
class LaunchResult:
    job_id: str
    workflow_id: str
    thread_id: str
    run_id: str


def workflow_id(job_id: str) -> str:
    if not isinstance(job_id, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,38}[a-z0-9]', job_id):
        raise ValueError('an explicit valid job id is required')
    return 'megatron-launch-' + job_id
