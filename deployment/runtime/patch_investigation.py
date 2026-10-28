"""Add one startup hook to the reviewed coordinator; preserve its guardrails."""
import hashlib
from pathlib import Path
import sys


def patch(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != '74d35e2a4303aca44324e3322e59da6233a883f866f8509c5c9e17557e78be03':
        raise RuntimeError('Coordinator differs from reviewed upstream; refusing to patch')
    source = path.read_text()
    anchor = '    if system_prompt is None:\n'
    if source.count(anchor) != 1:
        raise RuntimeError('Coordinator startup hook location is ambiguous')
    source = source.replace(anchor,
        '    from decepticon.middleware.fixed_investigation import FixedInvestigationMiddleware\n'
        '    from decepticon.middleware.planning_progress import PlanningProgressMiddleware\n'
        '    from decepticon.middleware.fixed_handoff import FixedHandoffMiddleware\n'
        '    middleware = [*middleware, FixedInvestigationMiddleware(backend), FixedHandoffMiddleware(backend), PlanningProgressMiddleware()]\n\n' + anchor)
    path.write_text(source)


if __name__ == '__main__':
    patch(Path(sys.argv[1]))
