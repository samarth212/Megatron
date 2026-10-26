"""Replace instance-local semaphores with job-wide, crash-safe tool slots."""
import hashlib
from pathlib import Path
import sys


def patch(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != 'cdd9498c98c82efada319bcc6ee7583db538ea219b1be428a2f8b2d519fd12f6':
        raise RuntimeError('RoE source differs from reviewed upstream; refusing to patch')
    source = path.read_text()
    source = source.replace('from decepticon.middleware._audit_sink import RoEAuditSink',
        'from decepticon.middleware.shared_limits import sync_gate, async_gate\nfrom decepticon.middleware._audit_sink import RoEAuditSink')
    source = source.replace('''        self._conc_lock = threading.Lock()
        self._conc_limit: int | None = None
        self._sync_sema: threading.Semaphore | None = None
        self._async_sema: asyncio.Semaphore | None = None
''', '')
    source = source.replace('with self._sync_gate(rules, gated):', 'with self._sync_gate(rules, gated, request.state.get("workspace_path")):')
    source = source.replace('async with self._async_gate(rules, gated):', 'async with self._async_gate(rules, gated, request.state.get("workspace_path")):')
    start = source.index('    def _resolve_limit(')
    end = source.index('    def _check_abort(', start)
    source = source[:start] + '''    @contextmanager
    def _sync_gate(self, rules: MachineEnforcement, gated: bool, workspace=None):
        limit = rules.max_concurrent_connections if gated else None
        if limit is None or limit <= 0:
            yield
            return
        with sync_gate(workspace, limit):
            yield

    @asynccontextmanager
    async def _async_gate(self, rules: MachineEnforcement, gated: bool, workspace=None):
        limit = rules.max_concurrent_connections if gated else None
        if limit is None or limit <= 0:
            yield
            return
        async with async_gate(workspace, limit):
            yield

''' + source[end:]
    path.write_text(source)


if __name__ == '__main__':
    patch(Path(sys.argv[1]))
