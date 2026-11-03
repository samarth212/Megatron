"""Offline deterministic closure accepted by Megatron's native receipt gate.

Runs the fork's scripted no-inference pipeline (no provider, no network) and
requires its final receipt to pass scripts/native_completion.py against the
same saved artifacts the monitor would read. Never a vulnerability claim.
"""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, '/repo/scripts')

from decepticon.artifacts import ArtifactRegistry
from decepticon.integrations.megatron import runtime_middleware
from decepticon.middleware.fixed_investigation import FixedInvestigationMiddleware
from decepticon.middleware.investigation_submission import submission_path
from decepticon.middleware.search_evidence import scoped_backend
from decepticon.middleware.search_policy import SearchSession
from deepagents.backends import FilesystemBackend
from deepagents.middleware.subagents import CompiledSubAgent, SubAgentMiddleware
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver
from types import SimpleNamespace

import yaml

from decepticon.middleware.opplan import OPPLANMiddleware
from decepticon.middleware.opplan_dispatch import planned_task_tool
from decepticon.middleware.search_runtime import SearchRuntimeMiddleware, SearchRuntimeState
from decepticon.middleware.workflow import WorkflowState
from decepticon.workflows import WorkflowCatalog


class ForbiddenModel(BaseChatModel):
    """Any coordinator inference is a test failure."""

    @property
    def _llm_type(self):
        return 'forbidden-coordinator'

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise AssertionError('Coordinator inference was invoked; deterministic flow regressed')


class ClosureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = self.root / 'workspace'
        (self.workspace / 'findings/evidence').mkdir(parents=True)
        self.workspace.joinpath('scope.md').write_text('Offline closure fixture. No network.')
        self.backend = FilesystemBackend(root_dir=self.root, virtual_mode=True)
        self.state = {'workspace_path': '/workspace', 'engagement_name': 'closure-fixture',
            'workflow_snapshot': WorkflowCatalog.default().resolve('bug-bounty', '2').model_dump_json(),
            'messages': [HumanMessage(content='Offline closure fixture')]}
        self.state.update(FixedInvestigationMiddleware(self.backend).before_model(self.state, None))
        self.investigator = self.state['fixed_investigation_id']
        self.state['search_state'] = SearchSession(thread_id='closure-thread', run_id='closure-run',
            started_at='2026-11-03T00:00:00Z').model_dump_json()
        self.submission = {'schema_version': 1, 'outcome': 'candidates', 'summary': 'Offline fixture controls.',
            'candidates': [{'key': 'only', 'title': 'Fixture claim', 'slug': 'fixture-claim',
                'severity': 'high', 'body': 'Offline fixture; never a real vulnerability claim.',
                'evidence_paths': ['findings/evidence/control.txt']}]}
        scoped_backend(self.backend, '/workspace').write('/workspace/findings/evidence/control.txt', 'fixture proof bytes')
        self.save()
        self.handles = SimpleNamespace(job_id='offline-closure', workflow_id='megatron-launch-offline-closure',
            thread_id='closure-thread', run_id='closure-run')

    def save(self):
        path = self.root / submission_path(self.investigator).lstrip('/')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.submission))

    def test_scripted_swarm_finalizes_without_coordinator_and_monitor_accepts(self):
        initial = deepcopy(self.state)
        case = self
        actors = []

        class FixtureState(WorkflowState, SearchRuntimeState):
            pass

        class Setup(AgentMiddleware):
            state_schema = FixtureState

            def before_agent(self, state, runtime):
                return {key: value for key, value in initial.items() if key not in ('messages', 'jump_to')}

        def investigator(state):
            actors.append('exploit')
            case.assertEqual(len(state['messages']), 1)
            case.save()
            return {'messages': [AIMessage(content='Fixture submission saved.')]}

        def specialist(role):
            def actor(state):
                import yaml
                actors.append(role)
                registry = ArtifactRegistry.model_validate_json(
                    (case.root / 'workspace/plan/artifact-registry.json').read_text())
                assignment = str(state['messages'][0].content)
                finding = next(a for a in registry.artifacts.values() if a.draft.kind == 'finding'
                    and str(a.document_uuid) in assignment)
                path = case.root / 'workspace' / finding.current_path
                parts = path.read_text().split('---', 2)
                metadata = yaml.safe_load(parts[1])
                if role == 'finding_verifier':
                    proof = case.root / 'workspace/findings/evidence/fresh-proof.txt'
                    proof.write_text('fixture positive vs negative controls; no network')
                    metadata.update(result_kind='vulnerability', verification_status='verified',
                        verification_rationale='Scripted controls differ; offline fixture only.',
                        evidence_pointer='findings/evidence/fresh-proof.txt',
                        evidence_manifest=[{'path': 'findings/evidence/fresh-proof.txt'}],
                        affected_target='fixture.invalid', affected_component='fixture',
                        cvss_score=7.5, cvss_vector='CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:N/A:N',
                        cvss_version='3.1')
                else:
                    metadata['report_status'] = 'complete'
                header = '\n'.join(f'{json.dumps(k)}: {json.dumps(v)}' for k, v in metadata.items())
                body = ('## Summary\nOffline fixture.\n## Verification\nScripted controls.\n'
                    '## Impact\nNo real claim.\n## Remediation\nFixture only.')
                path.write_text('---\n' + header + '\n---\n' + body)
                return {'messages': [AIMessage(content='Fixture specialist done.')]}
            return actor

        subagents = SubAgentMiddleware(backend=self.backend, subagents=[
            CompiledSubAgent(name='exploit', description='Fixture hunter', runnable=RunnableLambda(investigator)),
            CompiledSubAgent(name='finding_verifier', description='Fixture verifier', runnable=RunnableLambda(specialist('finding_verifier'))),
            CompiledSubAgent(name='finding_reporter', description='Fixture reporter', runnable=RunnableLambda(specialist('finding_reporter')))])
        subagents.tools = [planned_task_tool(subagents.tools[0], backend=self.backend)]
        middlewares = [Setup(), subagents, OPPLANMiddleware(backend=self.backend), SearchRuntimeMiddleware(self.backend),
            FixedInvestigationMiddleware(self.backend)]
        middlewares += runtime_middleware(self.backend)[1:]  # Real native hooks minus the seeded investigation.
        graph = create_agent(ForbiddenModel(), middleware=middlewares, checkpointer=InMemorySaver())
        config = {'configurable': {'thread_id': 'closure-thread', 'search_run_id': 'closure-run',
            'research_scope_digest': 'a' * 64}, 'recursion_limit': 200}

        class FakeJob:
            root = self.root
            workspace = self.workspace
            directory = self.root

        with patch.dict('os.environ', {'DECEPTICON_MEGATRON_RUNTIME': '1'}):
            result = graph.invoke({'messages': [HumanMessage(content='Run closure fixture')]}, config)

        self.assertEqual(actors, ['exploit', 'finding_verifier', 'finding_reporter'])
        receipt = json.loads(result['search_receipt'])
        self.assertEqual(receipt['disposition'], 'goal_met')
        session = json.loads(result['search_state'])
        self.assertEqual(session['status'], 'terminal')
        self.assertEqual(session['run_id'], 'closure-run')

        from native_completion import native_completion
        response = {'search_receipt': result['search_receipt'], 'search_state': result['search_state'],
            'plan_revision': result['plan_revision']}
        job = FakeJob()
        completion = native_completion(job, self.handles, response)
        self.assertIsNotNone(completion, 'Monitor receipt gate rejected the deterministic closure')
        self.assertEqual(completion['disposition'], 'goal_met')
        self.assertEqual(len(completion['verified']), 1)
        self.assertEqual(len(completion['reports']), 1)
        saved_report = self.root / completion['reports'][0]
        saved_finding = self.root / completion['verified'][0]
        self.assertTrue(saved_report.is_file() and saved_finding.is_file())

        from completion import saved_completion
        legacy = saved_completion(self.root, self.workspace)
        self.assertIsNotNone(legacy)
        self.assertEqual(len(legacy['verified']), 1)


if __name__ == '__main__':
    unittest.main()
