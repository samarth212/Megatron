"""Identify the host worker code loaded by a Temporal poller."""
import hashlib
from pathlib import Path


def worker_prefix(root):
    root = Path(root).resolve()
    digest = hashlib.sha256(str(root).encode())
    for path in sorted([*root.glob('orchestration/*.py'), *root.glob('scripts/*.py')]):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    return 'megatron-' + digest.hexdigest()[:20] + '-'
