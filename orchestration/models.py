from dataclasses import dataclass, field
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


@dataclass(frozen=True)
class EngagementRequest:
    job_id: str
    poll_seconds: int = 15
    stall_seconds: int = 900
    max_seconds: int = 7200


@dataclass(frozen=True)
class RunSnapshot:
    status: str
    progress: str
    reports: list[str] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    failure_reason: str | None = None
    completion_disposition: str | None = None


@dataclass(frozen=True)
class StopResult:
    stopped: bool


@dataclass(frozen=True)
class EngagementResult(LaunchResult):
    # Defaults let the CLI also read results from the older launch-only workflow.
    status: str = 'launched'
    reason: str = 'Launch-only workflow; investigation was not monitored'
    reports: list[str] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    stop_confirmed: bool | None = None
