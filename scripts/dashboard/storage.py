"""Bounded reads of owned files; no free-form filesystem access from the browser."""
import json
import os
from pathlib import Path
import stat
from .catalog import DashboardError


def read_owned(base, relative, maximum=1_000_000):
    if Path(base).is_symlink():
        raise DashboardError('INVALID_ARTIFACT', 'Artifact root is not owned by this job.', 404)
    base = Path(base).resolve()
    relative = Path(relative)
    if relative.is_absolute() or '..' in relative.parts:
        raise DashboardError('INVALID_ARTIFACT', 'Artifact is outside this job.', 404)
    path = base/relative
    if not path.resolve().is_relative_to(base) or any(p.is_symlink() for p in [path, *path.parents] if p != base.parent):
        raise DashboardError('INVALID_ARTIFACT', 'Artifact is outside this job.', 404)
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
                raise DashboardError('ARTIFACT_TOO_LARGE', 'Artifact cannot be displayed here.', 413)
            return stream.read(maximum + 1).decode('utf-8')
    except (OSError, UnicodeError):
        raise DashboardError('ARTIFACT_UNAVAILABLE', 'This artifact is not available.', 404) from None


def read_json(base, relative, default=None):
    try:
        return json.loads(read_owned(base, relative))
    except (DashboardError, ValueError):
        return default


def tail_events(base, relative, maximum=65536):
    """Tail only a regular owned log, without loading a whole engagement history."""
    if Path(base).is_symlink(): return []
    base = Path(base).resolve(); path = base/relative
    if path.is_symlink() or not path.resolve().is_relative_to(base):
        return []
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode): return []
            offset = max(0, info.st_size-maximum); stream.seek(offset)
            lines = stream.read(maximum).decode('utf-8', errors='replace').splitlines()
            if offset: lines = lines[1:]
        rows = []
        for line in lines:
            try: rows.append(json.loads(line))
            except ValueError: pass
        return [row for row in rows if isinstance(row, dict)]
    except OSError:
        return []
