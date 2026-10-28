"""Offline graph execution: real dispatch gate, synthetic investigator/model."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deepagents.backends.filesystem import FilesystemBackend
from deepagents.middleware.subagents import CompiledSubAgent, SubAgentMiddleware
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver

from decepticon.middleware.fixed_investigation import FixedInvestigationMiddleware, SEED_NOTE
from decepticon.middleware.opplan import OPPLANMiddleware
from decepticon.middleware.opplan_dispatch import planned_task_tool, validate_task_plan
from decepticon.middleware.workflow import WorkflowState
from decepticon.workflows import WorkflowCatalog


class RecordingModel(BaseChatModel):
    observations: list = []

    @property
    def _llm_type(self):
        return 'offline-test'

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.observations.append([message.type for message in messages])
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content='Investigator returned.'))])


class FixedInvestigationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = self.root / 'workspace'
        (self.workspace / 'plan').mkdir(parents=True)
        self.scope = 'Only the synthetic fixture. Read-only. No external requests.'
        (self.workspace / 'scope.md').write_text(self.scope)
        self.backend = FilesystemBackend(root_dir=self.root, virtual_mode=True)
        self.middleware = FixedInvestigationMiddleware(self.backend)
        self.state = {'engagement_name': 'offline-job', 'workspace_path': '/workspace',
            'workflow_snapshot': WorkflowCatalog.default().resolve('bug-bounty', '2').model_dump_json(),
            'messages': [HumanMessage(content='Investigate the approved fixture')],
            'scan_scope': {'instruction': 'Use the fixture only.'}}

    def seed(self):
        update = self.middleware.before_model(self.state, None)
        return dict(self.state, **update)

    def test_seeds_one_investigation_and_preserves_scope(self):
        state = self.seed()
        plan = json.loads((self.workspace / 'plan/opplan.json').read_text())
        self.assertEqual(plan['revision'], 1)
        self.assertEqual((self.workspace / 'plan/program-scope.md').read_text(), self.scope)
        investigations = [row for row in plan['objectives'] if row['notes'] == SEED_NOTE]
        self.assertEqual(len(investigations), 1)
        self.assertEqual(investigations[0]['status'], 'in-progress')
        self.assertEqual(investigations[0]['owner'], 'exploit')
        self.assertEqual(state['fixed_investigation_id'], investigations[0]['id'])
        self.assertEqual(state['fixed_prior_artifact_ids'], [])
        self.assertEqual(state['jump_to'], 'tools')
        call = state['messages'][0].tool_calls[0]
        self.assertIsNone(validate_task_plan(state, task_id=call['args']['task_id'],
            plan_revision=1, subagent_type='exploit', backend=self.backend))
        self.assertIn(self.scope, call['args']['description'])
        self.assertFalse((self.workspace / 'findings').exists())

    def test_checkpoint_prevents_redispatch(self):
        state = self.seed()
        before = (self.workspace / 'plan/opplan.json').read_bytes()
        self.assertIsNone(self.middleware.before_model(state, None))
        self.assertEqual((self.workspace / 'plan/opplan.json').read_bytes(), before)

    def test_recovers_seed_saved_before_dispatch_checkpoint(self):
        self.seed()
        plan = json.loads((self.workspace / 'plan/opplan.json').read_text())
        restored = dict(self.state, objectives=plan['objectives'], plan_revision=plan['revision'])
        update = self.middleware.before_model(restored, None)
        self.assertEqual(update['plan_revision'], 1)
        self.assertTrue(update['fixed_investigation_dispatched'])

    def test_existing_plan_is_not_replaced(self):
        state = dict(self.state, objectives=[{'id': 'existing', 'notes': 'operator-owned'}])
        self.assertIsNone(self.middleware.before_model(state, None))
        self.assertFalse((self.workspace / 'plan/opplan.json').exists())

    def test_missing_scope_or_failed_persistence_stops_dispatch(self):
        (self.workspace / 'scope.md').unlink()
        with self.assertRaisesRegex(RuntimeError, 'scope.md'):
            self.middleware.before_model(self.state, None)
        (self.workspace / 'scope.md').write_text(self.scope)
        with patch('decepticon.middleware.fixed_investigation._persist_opplan_to_backend', return_value='disk failure'):
            with self.assertRaisesRegex(RuntimeError, 'Could not seed'):
                self.middleware.before_model(self.state, None)

    def test_scope_gate_and_verifier_prerequisites_remain_enforced(self):
        state = self.seed()
        call = state['messages'][0].tool_calls[0]
        (self.workspace / 'plan/program-scope.md').unlink()
        self.assertIsNotNone(validate_task_plan(state, task_id=call['args']['task_id'],
            plan_revision=1, subagent_type='exploit', backend=self.backend))
        target = dict(state['objectives'][1], id='verifier', owner='finding_verifier',
            workflow_stage='verify', status='pending', blocked_by=[call['args']['task_id']])
        state['objectives'] = [*state['objectives'], target]
        self.assertIsNotNone(validate_task_plan(state, task_id='verifier', plan_revision=1,
            subagent_type='finding_verifier', backend=self.backend))

    def graph(self):
        seed_state = self.state

        class Setup(AgentMiddleware):
            state_schema = WorkflowState

            def before_agent(self, state, runtime):
                return {key: value for key, value in seed_state.items() if key != 'messages'}

        model = RecordingModel()
        calls = []

        def investigate(state):
            calls.append(('exploit', len(model.observations)))
            self.assertIn(self.scope, state['messages'][-1].content)
            return {'messages': [AIMessage(content='Synthetic evidence; no target contacted.')]}

        subagents = SubAgentMiddleware(backend=self.backend, subagents=[CompiledSubAgent(
            name='exploit', description='Offline investigator', runnable=RunnableLambda(investigate))])
        subagents.tools = [planned_task_tool(subagents.tools[0], backend=self.backend)]
        graph = create_agent(model, middleware=[Setup(), subagents,
            OPPLANMiddleware(backend=self.backend), self.middleware], checkpointer=InMemorySaver())
        return graph, model, calls

    def assert_graph_dispatch(self, asynchronous):
        graph, model, calls = self.graph()
        payload = {'messages': self.state['messages']}
        config = {'configurable': {'thread_id': 'offline-checkpoint'}}
        if asynchronous:
            result = asyncio.run(graph.ainvoke(payload, config))
        else:
            result = graph.invoke(payload, config)
        self.assertEqual(calls, [('exploit', 0)])
        self.assertEqual(len(model.observations), 1)
        self.assertIn('tool', model.observations[0])
        self.assertTrue(result['fixed_investigation_dispatched'])
        self.assertTrue(any(isinstance(m, ToolMessage) and m.status == 'success' for m in result['messages']))
        followup = {'messages': [HumanMessage(content='Review the saved result.')]}
        if asynchronous:
            asyncio.run(graph.ainvoke(followup, config))
        else:
            graph.invoke(followup, config)
        self.assertEqual(calls, [('exploit', 0)])

    def test_sync_graph_dispatches_before_first_coordinator_model_call(self):
        self.assert_graph_dispatch(False)

    def test_async_graph_dispatches_before_first_coordinator_model_call(self):
        self.assert_graph_dispatch(True)
