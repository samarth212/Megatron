"""Patch reviewed Decepticon bookkeeping and evidence checks, failing closed."""
import hashlib
from pathlib import Path
import sys


def replace(source, old, new, count=1):
    if source.count(old) != count:
        raise RuntimeError('Reviewed coordination patch anchor changed')
    return source.replace(old, new)


def patch(root):
    expected = {
        'middleware/search_tools.py': '4a0e484856bf38569cb18a361f32d214029b40018e567cf0524d9efe7b03e74c',
        'middleware/search_evidence.py': '63f7ce2a67755e83cbc6d9e2ab32f097e60bc71a39ede675fc85caecf83d0de4',
        'middleware/opplan_dispatch.py': '7424c988be86999e2a75b6f4cc29962dbca0bbcefec024931c722ad12c24b372',
        'tools/opplan.py': 'b7752f08e80f14f537bbd8fc5d65a68dd8d4d11446b5313e31fb04bbc440e365',
    }
    for name, digest in expected.items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != digest:
            raise RuntimeError('Coordination source differs from reviewed upstream: ' + name)
    path = root / 'middleware/search_tools.py'
    source = replace(path.read_text(), '    plan_revision: int\n', '    plan_revision: int | None = None\n', 2)
    source = replace(source, '            request.plan_revision,\n', '            int(runtime.state.get("plan_revision", 0)),\n', 2)
    path.write_text(source)

    path = root / 'middleware/opplan_dispatch.py'
    source = replace(path.read_text(), 'plan_revision=plan_revision,',
        'plan_revision=runtime.state.get("plan_revision", 0),', 2)
    source = replace(source, 'plan_revision: int,\n        runtime: ToolRuntime,',
        'plan_revision: int = 0,\n        runtime: ToolRuntime = None,', 2)
    source = replace(source, 'plan_revision: int = Field(ge=0, description="Revision observed when selecting task_id")',
        'plan_revision: int = Field(default=0, ge=0, description="Optional legacy hint; runtime binds the current plan revision")')
    path.write_text(source)

    path = root / 'tools/opplan.py'
    source = replace(path.read_text(), 'from decepticon.middleware.workflow_opplan import validate_workflow_plan',
        'from decepticon.middleware.coordination import completion_evidence, successful_objective_task_return\n'
        'from decepticon.middleware.workflow_opplan import validate_workflow_plan')
    source = replace(source, '        outcome: str | None = None,', '        outcome: ObjectiveOutcome | None = None,')
    anchor = '        versioned = bool(state.get("plan_revision", 0))\n'
    source = replace(source, anchor, anchor + '''        managed = objective_id == state.get("fixed_investigation_id") or objective_id in state.get("fixed_handoff_objective_ids", [])
        if managed and status == "completed":
            if target.get("status") == "pending" and successful_objective_task_return(state, objective_id):
                target["status"] = "in-progress"
            evidence_refs = completion_evidence(state, target, evidence_refs)
''')
    path.write_text(source)

    path = root / 'middleware/search_evidence.py'
    source = replace(path.read_text(), '        relative = evidence_path(path)\n', '''        try:
            relative = evidence_path(path)
        except ValueError:
            raise ArtifactError("Use engagement-relative evidence_pointer/evidence_manifest paths under an evidence directory") from None
''')
    source = replace(source, 'response[0].content is None:', 'not response[0].content:')
    source = replace(source, '        if role == "finding_verifier":\n', '''        if role == "finding_verifier":
            hashes = evidence_hashes(draft, backend)
            if draft.metadata.get("verification_status") == "verified" and not hashes:
                raise ArtifactError("Verified verdict requires evidence_pointer or evidence_manifest referencing saved nonempty proof files. Repair metadata using the existing independent proof; do not repeat target requests just to repair the document.")
''')
    source = replace(source, '"verified_evidence_hashes": evidence_hashes(draft, backend),',
        '"verified_evidence_hashes": hashes,')
    path.write_text(source)


if __name__ == '__main__':
    patch(Path(sys.argv[1]))
