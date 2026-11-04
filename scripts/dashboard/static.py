"""Serve only a built React app, never arbitrary repository files."""
import mimetypes
from .storage import read_owned
from .catalog import DashboardError


def asset(root, path):
    directory = root/'frontend/dist'
    if path == '/':
        relative = 'index.html'
    elif path.startswith('/assets/'):
        relative = path.lstrip('/')
    else:
        raise DashboardError('NOT_FOUND', 'Not found.', 404)
    try:
        content = read_owned(directory, relative, 4_000_000)
    except DashboardError:
        if path == '/':
            return b'<!doctype html><title>Megatron</title><p>Build the dashboard: <code>make dashboard-build</code>, then reload.</p>', 'text/html; charset=utf-8'
        raise
    return content.encode(), (mimetypes.guess_type(relative)[0] or 'text/plain')+'; charset=utf-8'
