"""Offline regression for the scope-reference loss at the finding handoff."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from deepagents.backends.filesystem import FilesystemBackend
from deepagents.middleware.subagents import CompiledSubAgent, SubAgentMiddleware
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver

from decepticon.artifacts import ActorContext, ArtifactDraft, ArtifactRegistry, CommitRequest, commit, create, materialize
from decepticon.middleware.artifact_backend import ArtifactFilesystemBackend
from decepticon.middleware.fixed_handoff import FixedHandoffMiddleware, HANDOFF_NOTE
from decepticon.middleware.fixed_investigation import FixedInvestigationMiddleware
from decepticon.middleware.opplan import OPPLANMiddleware
from decepticon.middleware.opplan_dispatch import planned_task_tool, validate_task_plan
from decepticon.middleware.search_policy import SearchSession
from decepticon.middleware.search_runtime import SearchRuntimeMiddleware, SearchRuntimeState
from decepticon.middleware.workflow import WorkflowState
from decepticon.tools.opplan import _persist_opplan_to_backend
from decepticon.workflows import WorkflowCatalog


class HandoffModel(BaseChatModel):
    revision: int
    objective_id: str
    assignment: str
    calls: int = 0
    offered: list = []

    @property
    def _llm_type(self):
        return 'offline-handoff'

    def bind_tools(self, tools, **kwargs):
        self.offered.append([getattr(tool, 'name', None) for tool in tools])
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls += 1
        if self.calls == 1:
            name, args = 'review_search', {'request': {'plan_revision': self.revision,
                'next_objective_id': self.objective_id, 'rationale': 'Review synthetic hunter evidence; independent proof is still required.'}}
        else:
            name, args = 'task', {'task_id': self.objective_id, 'plan_revision': self.revision,
                'subagent_type': 'finding_verifier', 'description': self.assignment}
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content='', tool_calls=[{
            'name': name, 'args': args, 'id': f'offline-call-{self.calls}', 'type': 'tool_call'}]))])


class FixedHandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = self.root / 'workspace'
        (self.workspace / 'plan').mkdir(parents=True)
        (self.workspace / 'scope.md').write_text('Synthetic fixture only. Read-only. No network.')
        self.backend = FilesystemBackend(root_dir=self.root, virtual_mode=True)
        self.state = {'engagement_name': 'offline-job', 'workspace_path': '/workspace',
            'workflow_snapshot': WorkflowCatalog.default().resolve('bug-bounty', '2').model_dump_json(),
            'messages': [HumanMessage(content='Synthetic investigation context.') ]}
        self.state.update(FixedInvestigationMiddleware(self.backend).before_model(self.state, None))
        self.state['messages'] = [HumanMessage(content='Synthetic investigation complete; no live finding.')]
        registry = create(ArtifactRegistry(), ArtifactDraft(kind='finding', title='Synthetic candidate',
            slug='synthetic-candidate', severity='high', body='Fixture only; never a real vulnerability.',
            metadata={'verification_status': 'unverified', 'report_status': 'draft'}), 'fixture-create')
        candidate = next(iter(registry.artifacts.values()))
        registry = commit(registry, CommitRequest(document_uuid=candidate.document_uuid,
            expected_revision=0, operation_key='fixture-commit', reason='Synthetic candidate handoff'),
            ActorContext(actor='offline-hunter', role='decepticon'))
        registry = materialize(registry, ArtifactFilesystemBackend(self.backend, '/workspace'))
        self.candidate = next(iter(registry.artifacts.values()))
        self.state['artifact_registry'] = registry.model_dump_json()
        (self.workspace / 'findings/info_observations-and-negative-results.md').write_text('Synthetic controls only.')
        (self.workspace / 'findings/candidate.json').write_text('{"test_fixture":true}')
        self.source = next(row for row in self.state['objectives'] if row['workflow_stage'] == 'validate')
        self.source.update(status='completed', outcome='finding', notes='Investigation complete; native status update replaced the startup notes.',
            evidence_refs=['/workspace/findings/candidate.json', '/workspace/findings/info_observations-and-negative-results.md'])
        self.state['plan_revision'] = 2
        error = _persist_opplan_to_backend(self.backend, '/workspace', self.state['objectives'],
            'offline-job', '', revision=2, facts=[], strict=True, expected_revision=1)
        self.assertIsNone(error)
        self.original = deepcopy(self.state['objectives'])
        self.guard = FixedHandoffMiddleware(self.backend)

    def handoff(self):
        result = self.guard.before_model(self.state, None)
        self.state.update(result)
        return result

    def test_completed_records_and_scope_refs_are_preserved_exactly(self):
        self.handoff()
        self.assertEqual(self.state['objectives'][:len(self.original)], self.original)
        pair = self.state['objectives'][len(self.original):]
        self.assertEqual([row['workflow_stage'] for row in pair], ['verify', 'report'])
        self.assertEqual([row['status'] for row in pair], ['pending', 'pending'])
        self.assertEqual(pair[0]['blocked_by'], [self.source['id']])
        self.assertEqual(pair[1]['blocked_by'], [pair[0]['id']])
        self.assertIn(str(self.candidate.document_uuid), pair[0]['description'])
        self.assertIn(self.candidate.current_path, pair[0]['description'])
        self.assertNotIn('/workspace/' + self.candidate.current_path, self.source['evidence_refs'])
        self.assertEqual(self.state['fixed_handoff_bindings'], {str(self.candidate.document_uuid): self.source['id']})
        self.assertEqual(self.state['plan_revision'], 3)
        self.assertIsNone(validate_task_plan(self.state, task_id=pair[0]['id'],
            plan_revision=3, subagent_type='finding_verifier', backend=self.backend))
        self.assertIsNotNone(validate_task_plan(self.state, task_id=pair[1]['id'],
            plan_revision=3, subagent_type='finding_reporter', backend=self.backend))
        self.assertIn('"verification_status":"unverified"', self.state['artifact_registry'])

    def test_repeated_hook_and_lost_checkpoint_do_not_duplicate_assignments(self):
        old = deepcopy(self.state)
        self.handoff()
        saved = (self.workspace / 'plan/opplan.json').read_bytes()
        self.assertIsNone(self.guard.before_model(self.state, None))
        recovered = self.guard.before_model(old, None)
        self.assertEqual(recovered['objectives'], self.state['objectives'])
        self.assertEqual(recovered['plan_revision'], 3)
        self.assertEqual((self.workspace / 'plan/opplan.json').read_bytes(), saved)

    def test_incomplete_investigation_unpublished_or_unrelated_finding_do_not_trigger(self):
        self.source['status'] = 'in-progress'
        self.assertIsNone(self.guard.before_model(self.state, None))
        self.source['status'] = 'completed'
        raw = self.state['artifact_registry']
        registry = ArtifactRegistry.model_validate_json(raw).model_copy(update={'materialized': False})
        self.state['artifact_registry'] = registry.model_dump_json()
        self.assertIsNone(self.guard.before_model(self.state, None))
        self.state['artifact_registry'] = raw
        self.state['fixed_prior_artifact_ids'] = [str(self.candidate.document_uuid)]
        self.assertIsNone(self.guard.before_model(self.state, None))

    def test_edited_handoff_notes_do_not_break_identity_or_duplicate_objectives(self):
        self.handoff()
        for row in self.state['objectives']:
            if row['workflow_stage'] in ('verify', 'report'):
                row['notes'] = 'Progress notes replaced by the coordinator.'
        self.assertIsNone(self.guard.before_model(self.state, None))
        self.assertEqual(len(self.state['fixed_handoff_objective_ids']), 2)

    def test_stable_id_recovers_without_checkpoint_identity_field(self):
        self.state.pop('fixed_investigation_id')
        self.handoff()
        self.assertEqual(len(self.state['fixed_handoff_objective_ids']), 2)

    def test_model_cannot_replace_the_application_managed_plan(self):
        self.handoff()
        request = SimpleNamespace(state=self.state, tool_call={'name': 'commit_opplan', 'id': 'forbidden-recommit'})
        def forbidden(_):
            raise AssertionError('Full plan replacement must not execute')
        self.assertEqual(self.guard.wrap_tool_call(request, forbidden).status, 'error')
        async def aforbidden(_):
            raise AssertionError('Full plan replacement must not execute')
        self.assertEqual(asyncio.run(self.guard.awrap_tool_call(request, aforbidden)).status, 'error')

    def test_completed_objective_met_still_routes_registered_candidates_for_review(self):
        self.source['outcome'] = 'objective-met'
        self.handoff()
        self.assertEqual(len(self.state['fixed_handoff_bindings']), 1)

    def test_missing_scope_and_persistence_failure_do_not_advance_state(self):
        scope = self.workspace / 'plan/program-scope.md'
        scope.unlink()
        with self.assertRaisesRegex(RuntimeError, 'Fixed handoff rejected'):
            self.guard.before_model(self.state, None)
        self.assertEqual(self.state['plan_revision'], 2)
        scope.write_text((self.workspace / 'scope.md').read_text())
        with patch('decepticon.middleware.fixed_handoff._persist_opplan_to_backend', return_value='disk failed'):
            with self.assertRaisesRegex(RuntimeError, 'could not save'):
                self.guard.before_model(self.state, None)
        self.assertEqual(self.state['objectives'], self.original)

    def test_stale_disk_revision_is_not_overwritten(self):
        path = self.workspace / 'plan/opplan.json'
        saved = json.loads(path.read_text())
        saved['revision'] = 99
        path.write_text(json.dumps(saved))
        before = path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'could not save'):
            self.guard.before_model(self.state, None)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.state['plan_revision'], 2)

    def graph(self):
        self.handoff()
        verify = next(row for row in self.state['objectives'] if row['workflow_stage'] == 'verify')
        for row in self.state['objectives']:
            if row['workflow_stage'] in ('verify', 'report'):
                row['notes'] = 'Coordinator progress notes.'
        fixture = deepcopy(self.state)
        fixture['search_state'] = SearchSession(thread_id='offline-thread', run_id='offline-run',
            started_at='2026-10-27T00:00:00+00:00').model_dump_json()
        fixture['search_task_events'] = {'offline-run:hunter': self.source['id']}

        class FixtureState(WorkflowState, SearchRuntimeState):
            pass

        class Setup(AgentMiddleware):
            state_schema = FixtureState

            def before_agent(self, state, runtime):
                return {key: value for key, value in fixture.items() if key != 'messages'}

        calls = []

        def verifier(state):
            self.assertEqual(len(state['messages']), 1)
            self.assertIn(str(self.candidate.document_uuid), state['messages'][0].content)
            calls.append('finding_verifier')
            return {'messages': [AIMessage(content='Synthetic verifier handoff received. No proof or verdict claimed.')]}

        subagents = SubAgentMiddleware(backend=self.backend, subagents=[CompiledSubAgent(
            name='finding_verifier', description='Synthetic independent verifier', runnable=RunnableLambda(verifier))])
        subagents.tools = [planned_task_tool(subagents.tools[0], backend=self.backend)]
        model = HandoffModel(revision=3, objective_id=verify['id'], assignment=verify['description'])
        graph = create_agent(model, middleware=[Setup(), subagents, OPPLANMiddleware(backend=self.backend),
            SearchRuntimeMiddleware(self.backend), self.guard], checkpointer=InMemorySaver(), interrupt_after=['tools'])
        return graph, model, calls

    def assert_native_handoff(self, asynchronous):
        graph, model, calls = self.graph()
        config = {'configurable': {'thread_id': 'offline-thread', 'search_run_id': 'offline-run'}}
        payload = {'messages': [HumanMessage(content='Review the synthetic completed investigation.')]}
        if asynchronous:
            asyncio.run(graph.ainvoke(payload, config))
            result = asyncio.run(graph.ainvoke(None, config))
        else:
            graph.invoke(payload, config)
            result = graph.invoke(None, config)
        self.assertEqual(calls, ['finding_verifier'])
        self.assertTrue(all('commit_opplan' not in names for names in model.offered))
        self.assertTrue(all({'review_search', 'update_objective', 'task'} <= set(names) for names in model.offered))
        self.assertEqual(result['objectives'][:len(self.original)], self.original)
        self.assertIn('"verification_status":"unverified"', result['artifact_registry'])
        self.assertEqual(len(result['fixed_handoff_objective_ids']), 2)

    def test_sync_native_review_and_independent_dispatch(self):
        self.assert_native_handoff(False)

    def test_async_native_review_and_independent_dispatch(self):
        self.assert_native_handoff(True)
