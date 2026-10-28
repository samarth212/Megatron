"""Append finding handoffs without asking the coordinator to rebuild its plan."""
from copy import deepcopy
import json
from uuid import NAMESPACE_URL, uuid5

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage

from decepticon.artifacts import ArtifactKind, ArtifactRegistry
from decepticon.middleware.fixed_investigation import SEED_NOTE
from decepticon.middleware.workflow_opplan import validate_workflow_plan
from decepticon.tools.opplan import (
    _evidence_error, _inspect_objective_rows, _persist_opplan_to_backend,
    _read_text_from_backend, _scoped_opplan_backend,
)
from decepticon.workflows import WorkflowSnapshot
from decepticon_core.types.engagement import Objective

HANDOFF_NOTE = 'megatron:fixed-handoff:v1:'


class FixedHandoffMiddleware(AgentMiddleware):
    def __init__(self, backend):
        self.backend = backend

    def before_model(self, state, runtime):
        raw = state.get('artifact_registry')
        pin = state.get('workflow_snapshot')
        if not raw or not pin:
            return None
        snapshot = WorkflowSnapshot.model_validate_json(pin)
        if (snapshot.id, snapshot.version) != ('bug-bounty', '2'):
            return None
        existing = state.get('objectives') or []
        sources = [row for row in existing if row.get('notes') == SEED_NOTE
                   and row.get('status') == 'completed' and row.get('workflow_stage') == 'validate']
        if not sources:
            return None
        registry = ArtifactRegistry.model_validate_json(raw)
        if not registry.materialized:
            return None  # Native publication/recovery must finish first.
        rows = deepcopy(existing)
        ids = {row['id'] for row in rows}
        for source in sources:
            refs = {ref.removeprefix('/workspace/') for ref in source.get('evidence_refs', [])}
            for artifact in registry.artifacts.values():
                if (artifact.draft.kind != ArtifactKind.FINDING or not artifact.revisions
                        or artifact.draft != artifact.revisions[-1].draft
                        or artifact.current_path not in refs):
                    continue
                key = f"{state['engagement_name']}:{source['id']}:{artifact.document_uuid}"
                verify_id = str(uuid5(NAMESPACE_URL, 'megatron:verify:' + key))
                report_id = str(uuid5(NAMESPACE_URL, 'megatron:report:' + key))
                path = '/workspace/' + artifact.current_path
                identity = (f'Finding UUID {artifact.document_uuid}; canonical file {path}; '
                            f'committed revision {artifact.revision}. ')
                specs = [
                    (verify_id, 'verify', 'finding_verifier', source['id'],
                     'Independently verify ' + artifact.label,
                     identity + 'Read the approved scope and RoE. Independently reproduce the claim '
                     'with fresh positive and negative controls within all existing limits. Edit only '
                     'the assigned canonical finding; return a verified, false_positive or unverified '
                     'verdict with exact evidence paths and caveats. Do not infer success from the hunter report.',
                     ['Independent reproduction and controls are saved, or an explicit blocker is recorded.',
                      'The canonical finding has an independent verdict and rationale.',
                      'Record /workspace/plan/artifact-registry.json as workflow evidence after native import.']),
                    (report_id, 'report', 'finding_reporter', verify_id,
                     'Prepare the reviewed draft for ' + artifact.label,
                     identity + 'Read the independent verdict and evidence. Preserve that verdict; '
                     'complete and check the canonical finding only. Refuted or blocked claims remain '
                     'coverage/limitations, not verified vulnerabilities. Return to the coordinator for '
                     'the aggregate /workspace/report/security-assessment-report.md. No external submission.',
                     ['The canonical draft preserves the independent verdict and cited evidence.',
                      'The coordinator saves and reviews /workspace/report/security-assessment-report.md before completion.']),
                ]
                for identifier, stage, owner, dependency, title, description, criteria in specs:
                    note = HANDOFF_NOTE + key + ':' + stage
                    if identifier in ids:
                        row = next(row for row in rows if row['id'] == identifier)
                        if (row.get('notes') != note or row.get('owner') != owner
                                or row.get('workflow_stage') != stage or row.get('blocked_by') != [dependency]):
                            raise RuntimeError('Fixed handoff objective identity changed; review required')
                        continue
                    row = Objective(id=identifier, phase='reporting', workflow_stage=stage,
                        title=title, description=description, acceptance_criteria=criteria,
                        priority=1, owner=owner, status='pending', blocked_by=[dependency],
                        notes=note).model_dump(mode='json')
                    rows.append(row)
                    ids.add(identifier)
        if rows == existing:
            return None
        workspace = state.get('workspace_path')
        inspection = _inspect_objective_rows(rows, state.get('plan_facts', []))
        if inspection.issues:
            raise RuntimeError('Fixed handoff produced an invalid objective graph')
        error = validate_workflow_plan(snapshot, [Objective.model_validate(row) for row in rows],
            lambda refs: _evidence_error(self.backend, workspace, refs))
        if error:
            raise RuntimeError('Fixed handoff rejected: ' + error)
        revision = state.get('plan_revision', 0)
        backend = _scoped_opplan_backend(self.backend, workspace)
        if backend is None:
            raise RuntimeError('Fixed handoff requires the engagement workspace backend')
        disk, error = _read_text_from_backend(backend, '/workspace/plan/opplan.json')
        if error or disk is None:
            raise RuntimeError('Fixed handoff cannot read the saved plan')
        saved = json.loads(disk)
        facts = state.get('plan_facts') or []
        # Recover a save completed just before its graph checkpoint was lost.
        saved_rows = {row['id']: row for row in saved.get('objectives', [])}
        recovered = (saved.get('revision') == revision + 1
            and saved.get('engagement_name') == state['engagement_name']
            and saved.get('threat_profile') == state.get('threat_profile', '')
            and saved.get('facts', []) == facts
            and len(saved.get('objectives', [])) == len(rows)
            and saved_rows == {row['id']: row for row in rows})
        if not recovered:
            error = _persist_opplan_to_backend(self.backend, workspace, rows,
                state['engagement_name'], state.get('threat_profile', ''), revision=revision + 1,
                facts=facts, strict=True, expected_revision=revision)
            if error:
                raise RuntimeError('Fixed handoff could not save plan: ' + error)
        return {'objectives': rows, 'plan_revision': revision + 1}

    async def abefore_model(self, state, runtime):
        from anyio import to_thread
        return await to_thread.run_sync(self.before_model, state, runtime)

    @staticmethod
    def _request(request):
        handoffs = [row for row in request.state.get('objectives', [])
                    if row.get('notes', '').startswith(HANDOFF_NOTE)]
        if not handoffs:
            return request
        text = ('Megatron has already added the verifier/reporter objectives in application code. '
                'Preserve the completed scope/investigation and their evidence references. '
                'Use get_objective/update_objective for acceptance/status, and review_search before '
                'task dispatch. Use the existing objective IDs and current revision; include the '
                'assigned canonical UUID/path in each task description. Never self-verify. '
                'Complete verification before reporting; produce honest coverage for rejected/blocked '
                'claims. The coordinator owns the aggregate assessment. Plan replacement is unavailable '
                'for this fixed handoff. Existing scope, budget, proof and finalization gates still apply.')
        content = list(request.system_message.content_blocks) if request.system_message else []
        content.append({'type': 'text', 'text': text})
        tools = [tool for tool in request.tools
                 if (tool.get('name') if isinstance(tool, dict) else getattr(tool, 'name', None)) != 'commit_opplan']
        return request.override(system_message=SystemMessage(content=content), tools=tools)

    def wrap_model_call(self, request, handler):
        return handler(self._request(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._request(request))
