"""Scripted full native handoff/report/finalization, not a live swarm test.

No provider or network calls. Synthetic positive/control responses exercise
real verification, registry imports, objective gates and the final receipt.
"""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import yaml
from deepagents.middleware.subagents import CompiledSubAgent, SubAgentMiddleware
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver

import test_fixed_handoff as fixture
from test_offline_flow import ScriptedSandbox, verify
from decepticon.artifacts import ArtifactRegistry
from decepticon.middleware.opplan import OPPLANMiddleware
from decepticon.middleware.opplan_dispatch import planned_task_tool
from decepticon.middleware.planning_progress import PlanningProgressMiddleware, evidence_snapshot
from decepticon.middleware.search_runtime import SearchRuntimeMiddleware, SearchRuntimeState
from decepticon.middleware.search_policy import SearchSession
from decepticon.middleware.workflow import WorkflowState
from decepticon.tools.reporting.finding_quality import check_finding_content

VECTOR = 'CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:N/A:N'


class PipelineModel(BaseChatModel):
    steps: list
    candidate_id: str
    calls: int = 0
    assessment_uuid: str = ''
    offered: list = []

    @property
    def _llm_type(self):
        return 'scripted-native-pipeline'

    def bind_tools(self, tools, **kwargs):
        self.offered.append([getattr(tool, 'name', None) for tool in tools])
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        latest = next((m for m in reversed(messages) if isinstance(m, ToolMessage)), None)
        if latest is not None and latest.status == 'error':
            raise AssertionError('Native pipeline tool failed: ' + str(latest.content))
        if self.calls == len(self.steps):
            self.calls += 1
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content='Scripted fixture finished; no live vulnerability claim.'))])
        if self.calls > len(self.steps):
            raise AssertionError('Native finalization did not accept the scripted receipt')
        name, original = self.steps[self.calls]
        args = deepcopy(original)
        if name == 'create_artifact':
            finding = json.loads(latest.content)
            revision = finding['revisions'][-1]
            args['draft']['links'] = [{'relation': 'reports', 'document_uuid': self.candidate_id,
                'revision': revision['revision'], 'content_hash': revision['content_hash']}]
        if name == 'commit_artifact':
            documents = json.loads(latest.content)['documents']
            self.assessment_uuid = next(row['document_uuid'] for row in documents if row['label'].startswith('REPORT-'))
            args['request']['document_uuid'] = self.assessment_uuid
        if name == 'finalize_search':
            args['request']['report_document_uuid'] = self.assessment_uuid
        self.calls += 1
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content='', tool_calls=[{
            'name': name, 'args': args, 'id': f'pipeline-{self.calls}', 'type': 'tool_call'}]))])


class FixedPipelineTests(unittest.TestCase):
    setUp = fixture.FixedHandoffTests.setUp
    handoff = fixture.FixedHandoffTests.handoff

    def pipeline(self, fast=False):
        self.handoff()
        verifier = next(row for row in self.state['objectives'] if row['workflow_stage'] == 'verify')
        reporter = next(row for row in self.state['objectives'] if row['workflow_stage'] == 'report')
        fixture_state = deepcopy(self.state)
        fixture_state['search_state'] = SearchSession(thread_id='pipeline-thread', run_id='pipeline-run',
            started_at='2026-10-27T00:00:00+00:00').model_dump_json()
        fixture_state['search_task_events'] = {'pipeline-run:hunter': self.source['id']}
        candidate = self.candidate
        path = self.workspace / candidate.current_path
        actors = []

        def read_document():
            parts = path.read_text().split('---', 2)
            return yaml.safe_load(parts[1]), parts[2].strip()

        def save_document(metadata, body):
            header = '\n'.join(f'{json.dumps(key)}: {json.dumps(value)}' for key, value in metadata.items())
            path.write_text('---\n' + header + '\n---\n\n' + body + '\n')

        def independent_verifier(state):
            self.assertEqual(len(state['messages']), 1)
            self.assertIn(str(candidate.document_uuid), state['messages'][0].content)
            actors.append('finding_verifier')
            # Real verification tool, scripted positive/control transport only.
            sandbox = ScriptedSandbox('pipeline')
            result = verify('pipeline', sandbox)
            self.assertTrue(result['validated'])
            proof = self.workspace / 'findings/evidence/independent-verification.json'
            proof.parent.mkdir(parents=True, exist_ok=True)
            proof.write_text(json.dumps({'test_fixture': True, 'verification': result}))
            metadata, _ = read_document()
            metadata.update(result_kind='vulnerability', verification_status='verified',
                verification_rationale='Synthetic positive and negative controls differ; not a real vulnerability.',
                evidence_pointer='findings/evidence/independent-verification.json',
                affected_target='http://synthetic.invalid', affected_component='fixture',
                cvss_vector=VECTOR, cvss_score=7.5, cvss_version='3.1', report_status='draft', test_fixture=True)
            save_document(metadata, '## Summary\nSynthetic fixture only.\n## Verification\nScripted controls, no target traffic.\n'
                '## Impact\nNo real-world impact claimed.\n## Remediation\nNo real deployment was tested.')
            return {'messages': [AIMessage(content='Synthetic independent proof saved; native import must validate the document.')]}

        def finding_reporter(state):
            self.assertEqual(len(state['messages']), 1)
            actors.append('finding_reporter')
            metadata, body = read_document()
            self.assertEqual(metadata['verification_status'], 'verified')
            self.assertTrue(metadata['verified_evidence_hashes'])
            self.assertFalse(check_finding_content(candidate.current_path, path.read_text(),
                evidence_exists=lambda ref: (self.workspace / ref).is_file()))
            metadata['report_status'] = 'complete'
            # Native import must prevent a reporter from replacing the verdict.
            metadata['verification_status'] = 'false_positive'
            save_document(metadata, body + '\n## Caveats\nThis is a scripted offline fixture, not live proof.')
            return {'messages': [AIMessage(content='Canonical fixture report completed; preserve the independent verdict.')]}

        class FixtureState(WorkflowState, SearchRuntimeState):
            pass

        class Setup(AgentMiddleware):
            state_schema = FixtureState

            def before_agent(self, state, runtime):
                return {key: value for key, value in fixture_state.items() if key != 'messages'}

        steps = [
            ('review_search', {'request': {'plan_revision': 3, 'next_objective_id': verifier['id'], 'rationale': 'Independent fixture proof is required.'}}),
            ('task', {'task_id': verifier['id'], 'plan_revision': 3, 'subagent_type': 'finding_verifier', 'description': verifier['description']}),
            ('get_objective', {'objective_id': verifier['id']}),
            ('update_objective', {'objective_id': verifier['id'], 'status': 'in-progress', 'notes': 'Independent fixture proof returned.'}),
            ('get_objective', {'objective_id': verifier['id']}),
            ('update_objective', {'objective_id': verifier['id'], 'status': 'completed', 'outcome': 'objective-met',
                'notes': 'Accepted native independent fixture revision.', 'evidence_refs': ['/workspace/plan/artifact-registry.json', '/workspace/' + candidate.current_path]}),
            ('review_search', {'request': {'plan_revision': 5, 'next_objective_id': reporter['id'], 'rationale': 'Independent fixture verdict was imported; prepare its report.'}}),
            ('task', {'task_id': reporter['id'], 'plan_revision': 5, 'subagent_type': 'finding_reporter', 'description': reporter['description']}),
            ('get_objective', {'objective_id': reporter['id']}),
            ('update_objective', {'objective_id': reporter['id'], 'status': 'in-progress', 'notes': 'Canonical fixture report returned.'}),
            ('inspect_artifacts', {'document_uuid': str(candidate.document_uuid)}),
            ('create_artifact', {'operation_key': 'fixture-assessment', 'draft': {
                'kind': 'assessment_report', 'title': 'Scripted fixture assessment', 'slug': 'scripted-fixture-assessment',
                'body': '# Scripted offline assessment\n\nNo real target or vulnerability was tested. See the pinned synthetic finding.',
                'metadata': {'test_fixture': True}}}),
            ('commit_artifact', {'request': {'expected_revision': 0, 'operation_key': 'fixture-assessment-commit', 'reason': 'Save scripted assessment.'}}),
            ('get_objective', {'objective_id': reporter['id']}),
            ('update_objective', {'objective_id': reporter['id'], 'status': 'completed', 'outcome': 'objective-met',
                'notes': 'Scripted assessment saved and checked.', 'evidence_refs': ['/workspace/report/security-assessment-report.md']}),
            ('review_search', {'request': {'plan_revision': 7, 'next_objective_id': None, 'rationale': 'All scripted fixture objectives are reconciled.'}}),
            ('finalize_search', {'request': {'disposition': 'goal_met', 'plan_revision': 7, 'reason': 'Synthetic fixture gates passed; no live finding claimed.'}}),
        ]
        if fast:
            reduced = []
            inspected = set()
            for name, original in steps:
                args = deepcopy(original)
                if name == 'update_objective' and args.get('status') == 'in-progress':
                    continue
                if name == 'get_objective':
                    if args['objective_id'] in inspected:
                        continue
                    inspected.add(args['objective_id'])
                if name in ('review_search', 'finalize_search'):
                    args['request'].pop('plan_revision')
                if name == 'task':
                    args.pop('plan_revision')
                if name == 'update_objective':
                    args['evidence_refs'] = [candidate.current_path] if args['objective_id'] == verifier['id'] else []
                reduced.append((name, args))
            steps = reduced
        model = PipelineModel(steps=steps, candidate_id=str(candidate.document_uuid))
        subagents = SubAgentMiddleware(backend=self.backend, subagents=[
            CompiledSubAgent(name='finding_verifier', description='Synthetic verifier', runnable=RunnableLambda(independent_verifier)),
            CompiledSubAgent(name='finding_reporter', description='Synthetic reporter', runnable=RunnableLambda(finding_reporter))])
        subagents.tools = [planned_task_tool(subagents.tools[0], backend=self.backend)]
        graph = create_agent(model, middleware=[Setup(), subagents, OPPLANMiddleware(backend=self.backend),
            SearchRuntimeMiddleware(self.backend), self.guard, PlanningProgressMiddleware()], checkpointer=InMemorySaver())
        return graph, model, actors

    def run_pipeline(self, asynchronous, fast=False):
        graph, model, actors = self.pipeline(fast)
        config = {'configurable': {'thread_id': 'pipeline-thread', 'search_run_id': 'pipeline-run',
            'research_scope_digest': 'a' * 64}, 'recursion_limit': 250}
        payload = {'messages': [HumanMessage(content='Run the scripted offline fixture pipeline.') ]}
        # The backend maps virtual /workspace to this temporary fixture directory.
        with patch('decepticon.middleware.planning_progress.evidence_snapshot',
                   side_effect=lambda _: evidence_snapshot(self.workspace)):
            result = asyncio.run(graph.ainvoke(payload, config)) if asynchronous else graph.invoke(payload, config)
        self.assertEqual(actors, ['finding_verifier', 'finding_reporter'])
        self.assertEqual(result['objectives'][:len(self.original)], self.original)
        self.assertTrue(all(row['status'] == 'completed' for row in result['objectives']))
        registry = ArtifactRegistry.model_validate_json(result['artifact_registry'])
        candidate = registry.artifacts[str(self.candidate.document_uuid)]
        self.assertEqual([revision.author.role for revision in candidate.revisions], ['decepticon', 'finding_verifier', 'reporter'])
        self.assertEqual(candidate.draft.metadata['verification_status'], 'verified')
        self.assertEqual(candidate.draft.metadata['report_status'], 'complete')
        self.assertEqual(json.loads(result['search_receipt'])['disposition'], 'goal_met')
        self.assertTrue(all('commit_opplan' not in names for names in model.offered))
        sys.path.insert(0, '/repo/scripts')
        from completion import saved_completion
        saved = saved_completion(self.root, self.workspace)
        self.assertIsNotNone(saved)
        self.assertEqual(len(saved['verified']), 1)
        self.assertEqual(len(saved['reports']), 1)

    def test_sync_native_verification_reporting_and_final_receipt(self):
        self.run_pipeline(False)

    def test_async_native_verification_reporting_and_final_receipt(self):
        self.run_pipeline(True)

    def test_sync_server_owned_revisions_transitions_and_artifact_paths(self):
        self.run_pipeline(False, fast=True)

    def test_async_server_owned_revisions_transitions_and_artifact_paths(self):
        self.run_pipeline(True, fast=True)
