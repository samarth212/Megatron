"""Job identities and paths. Selecting a job never moves or rewrites another job."""
import contextlib
import datetime as dt
import fcntl
import json
import os
from dataclasses import dataclass
from pathlib import Path
import re
import tempfile
import uuid

JOB_ID = re.compile(r"[a-z0-9][a-z0-9-]{1,38}[a-z0-9]\Z")


def validate_id(value):
    if not isinstance(value, str) or not JOB_ID.fullmatch(value):
        raise ValueError('job id must be 3-40 lowercase letters, digits, or internal hyphens')
    return value


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@dataclass(frozen=True)
class Job:
    root: Path
    id: str | None
    program: str
    slot: int = 0

    @property
    def directory(self):
        return self.root / '.local' / 'jobs' / self.id if self.id else self.root / '.local'

    @property
    def workspace(self):
        return self.directory / 'engagement'

    @property
    def supervisor(self):
        return self.directory / 'supervisor'

    @property
    def secrets(self):
        return self.directory / 'secrets'

    @property
    def evidence(self):
        return self.directory / 'evidence'

    @property
    def stack_env(self):
        return self.secrets / 'stack.env'

    @property
    def engagement(self):
        return self.id or self.program

    @property
    def profile(self):
        return 'lab' if self.program == 'local-lab' else 'live'

    @property
    def project(self):
        return 'megatron-' + self.id if self.id else 'bug-bounty-local'

    @property
    def ports(self):
        offset = self.slot * 10
        return {'api': 12024 + offset}

    @property
    def api(self):
        return f"http://127.0.0.1:{self.ports['api']}"


def load(root, job_id):
    root = Path(root)
    job_id = validate_id(job_id)
    directory = root / '.local/jobs' / job_id
    if directory.is_symlink():
        raise ValueError('job directory cannot be a symlink')
    data = json.loads((directory / 'job.json').read_text())
    if data.get('id') != job_id or data.get('schema_version') != 1:
        raise ValueError('job manifest identity mismatch')
    program = data.get('program')
    if not isinstance(program, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,39}', program):
        raise ValueError('invalid program in job manifest')
    slot = data.get('slot')
    if type(slot) is not int or not 0 <= slot < 1000:
        raise ValueError('invalid job port slot')
    return Job(root, job_id, program, slot)


def selected(root, job_id=None):
    root = Path(root)
    explicit = job_id or os.environ.get('BB_JOB_ID')
    if explicit:
        return load(root, explicit)
    pointer = root / '.local/active-job.json'
    if pointer.exists():
        return load(root, json.loads(pointer.read_text())['job_id'])
    # Read old single-job installations in place. New configurations never use
    # this layout and no migration copies old findings into a new job.
    program = root / '.local/program'
    name = program.read_text().strip() if program.is_file() else 'local-lab'
    return Job(root, None, name)


def activate(job):
    if job.id is None:
        raise ValueError('only a named job can become active')
    atomic_json(job.root / '.local/active-job.json', {'job_id': job.id})


def create(root, program, job_id=None):
    root = Path(root)
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,39}', program):
        raise ValueError('invalid program name')
    job_id = validate_id(job_id or 'job-' + uuid.uuid4().hex[:12])
    directory = root / '.local/jobs'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / '.create.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        destination = directory / job_id
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f'job {job_id} already exists')
        slots = [load(root, path.name).slot for path in directory.iterdir()
                 if path.is_dir() and (path / 'job.json').is_file()]
        slot = max(slots, default=-1) + 1
        if slot >= 1000:
            raise ValueError('no job port slots left')
        destination.mkdir(mode=0o700)
        atomic_json(destination / 'job.json', {
            'schema_version': 1, 'id': job_id, 'program': program, 'slot': slot,
            'created_at': dt.datetime.now(dt.timezone.utc).isoformat(),
        })
    return load(root, job_id)


@contextlib.contextmanager
def lock(job, name, *, blocking=True):
    """Locks are per job; different jobs never share controller/config locks."""
    job.supervisor.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (job.supervisor / (name + '.lock')).open('a') as stream:
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        fcntl.flock(stream, flags)
        yield


def compose(job, docker='docker'):
    command = [docker, 'compose', '--project-name', job.project, '--env-file', str(job.stack_env),
               '-f', str(job.root / 'compose.yaml')]
    override = job.directory / 'compose.override.yaml'
    if override.is_symlink():
        raise ValueError('job Compose override cannot be a symlink')
    if override.is_file():
        command += ['-f', str(override)]
    return command + ['--profile', job.profile]


def deployment_environment(job):
    """Use the selected job's compiled values, not ambient values from another job."""
    env = os.environ.copy()
    for line in job.stack_env.read_text().splitlines():
        if not line or line.startswith('#'):
            continue
        key, separator, value = line.partition('=')
        if not separator or not re.fullmatch(r'[A-Z][A-Z0-9_]*', key):
            raise ValueError('invalid compiled stack environment')
        if len(value) >= 2 and value.startswith("'") and value.endswith("'"):
            value = value[1:-1]
        env[key] = value
    if job.id:
        expected = {
            'BB_JOB_ID': job.id, 'BB_ENGAGEMENT': job.engagement,
            'BB_WORKSPACE': str(job.workspace), 'BB_STACK_ENV': str(job.stack_env),
            'BB_COMPOSE_PROJECT': job.project,
            'BB_API_PORT': str(job.ports['api']),
        }
        for key, value in expected.items():
            if env.get(key) != value:
                raise ValueError(f'compiled {key} does not match the selected job; reconfigure it')
    env['COMPOSE_PROFILES'] = job.profile
    return env
