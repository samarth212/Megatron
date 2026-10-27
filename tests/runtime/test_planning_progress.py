"""Exercise the planning cutoff without targets or provider calls."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import InMemorySaver

from decepticon.middleware.planning_progress import PlanningProgressMiddleware, PlanningProgressState


class LoopModel(BaseChatModel):
    calls: int = 0

    @property
    def _llm_type(self):
        return 'offline-planning-loop'

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls += 1
        message = AIMessage(content='', tool_calls=[{
            'name': 'list_objectives', 'id': str(uuid4()), 'args': {}, 'type': 'tool_call'}])
        return ChatResult(generations=[ChatGeneration(message=message)])


class PlanningProgressTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        (self.workspace / 'plan').mkdir()
        self.guard = PlanningProgressMiddleware()
        self.state = {'workspace_path': str(self.workspace), 'engagement_name': 'offline-job',
            'messages': [HumanMessage(content='Use synthetic fixtures only.')]}
        self.runtime = SimpleNamespace(config={'configurable': {'thread_id': 'offline-thread'}})
        self.check()

    def check(self):
        with patch('decepticon.middleware.planning_progress.get_config', return_value=self.runtime.config):
            self.state.update(self.guard.before_model(self.state, self.runtime))

    def result(self, name='commit_opplan', status='success', content='revision changed'):
        call = str(uuid4())
        self.state['messages'] += [AIMessage(content='', tool_calls=[{
            'name': name, 'id': call, 'args': {}, 'type': 'tool_call'}]),
            ToolMessage(content=content, tool_call_id=call, status=status, id=str(uuid4()))]
        self.check()

    def test_stale_errors_and_successful_plan_revisions_both_count(self):
        for index in range(7):
            self.result(status='error' if index % 2 else 'success')
        (self.workspace / 'plan/opplan.json').write_text('{"revision":99}')
        (self.workspace / 'events.jsonl').write_text('busy planning log')
        with self.assertRaisesRegex(RuntimeError, 'PLANNING_STALLED: stopped after 8'):
            self.result('list_objectives')
        marker = json.loads((self.workspace / 'plan/progress-cutoff.json').read_text())
        self.assertEqual(marker['planning_calls'], 8)
        self.assertEqual(marker['thread_id'], 'offline-thread')
        self.assertNotIn('content', marker)

    def test_only_successful_dispatch_resets_the_count(self):
        for _ in range(6):
            self.result()
        self.result('task', status='error', content='OPPLAN dispatch rejected')
        self.assertEqual(self.state['planning_calls_without_progress'], 6)
        self.result('task', content='Error: unknown specialist')
        self.assertEqual(self.state['planning_calls_without_progress'], 6)
        self.result('read_file', content='old evidence read')
        self.assertEqual(self.state['planning_calls_without_progress'], 6)
        self.result('task', content='specialist returned')
        self.assertEqual(self.state['planning_calls_without_progress'], 0)

    def test_new_evidence_resets_but_touching_or_rewriting_same_bytes_does_not(self):
        for _ in range(5):
            self.result()
        (self.workspace / 'evidence').mkdir()
        evidence = self.workspace / 'evidence/proof.json'
        evidence.write_text('{"synthetic":true,"status":200}')
        self.result('record_plan_fact')
        self.assertEqual(self.state['planning_calls_without_progress'], 0)
        evidence.touch()
        self.result()
        evidence.write_text('{"synthetic":true,"status":200}')
        self.result()
        self.assertEqual(self.state['planning_calls_without_progress'], 2)
        evidence.write_text('{"synthetic":true,"status":403}')
        self.result()
        self.assertEqual(self.state['planning_calls_without_progress'], 0)

    def test_empty_files_symlinks_and_deletions_do_not_reset(self):
        (self.workspace / 'findings').mkdir()
        empty = self.workspace / 'findings/empty.md'
        empty.touch()
        (self.workspace / 'findings/link').symlink_to(self.workspace / 'plan')
        self.result()
        empty.unlink()
        self.result()
        self.assertEqual(self.state['planning_calls_without_progress'], 2)

    def test_same_result_is_not_counted_twice(self):
        self.result()
        self.check()
        self.assertEqual(self.state['planning_calls_without_progress'], 1)

    def graph(self, *, saver=None, interrupt=False):
        fixture = self.state

        class Setup(AgentMiddleware):
            state_schema = PlanningProgressState

            def before_agent(self, state, runtime):
                return {'workspace_path': fixture['workspace_path'], 'engagement_name': 'offline-job'}

        # Add the normal engagement channels alongside the guard's private fields.
        from decepticon.middleware.opplan import OPPLANState
        Setup.state_schema = type('FixtureState', (PlanningProgressState, OPPLANState), {})

        model = LoopModel()
        tool_calls = []

        def list_objectives() -> str:
            tool_calls.append('list_objectives')
            return 'Synthetic unchanged plan; no target contacted.'

        async def alist_objectives() -> str:
            return list_objectives()

        tool = StructuredTool.from_function(name='list_objectives', func=list_objectives,
            coroutine=alist_objectives, description='Synthetic planning tool')
        graph = create_agent(model, tools=[tool], middleware=[Setup(), self.guard],
            checkpointer=saver or InMemorySaver(), interrupt_after=['tools'] if interrupt else None)
        return graph, model, tool_calls

    def assert_graph_cutoff(self, asynchronous):
        graph, model, calls = self.graph()
        payload = {'messages': [HumanMessage(content='Loop with synthetic tools.') ]}
        config = {'configurable': {'thread_id': 'offline-thread'}}
        with self.assertRaisesRegex(RuntimeError, 'PLANNING_STALLED'):
            if asynchronous:
                asyncio.run(graph.ainvoke(payload, config))
            else:
                graph.invoke(payload, config)
        self.assertEqual(model.calls, 8)
        self.assertEqual(len(calls), 8)

    def test_sync_graph_stops_before_a_ninth_model_call(self):
        self.assert_graph_cutoff(False)

    def test_async_graph_stops_before_a_ninth_model_call(self):
        self.assert_graph_cutoff(True)

    def test_counter_survives_graph_reconstruction_and_checkpoint_resume(self):
        saver = InMemorySaver()
        graph, model, calls = self.graph(saver=saver, interrupt=True)
        config = {'configurable': {'thread_id': 'offline-thread'}}
        graph.invoke({'messages': [HumanMessage(content='Synthetic loop.')]}, config)
        for _ in range(3):
            graph.invoke(None, config)
        self.assertEqual(model.calls, 4)
        graph, resumed_model, resumed_calls = self.graph(saver=saver, interrupt=True)
        for _ in range(4):
            graph.invoke(None, config)
        with self.assertRaisesRegex(RuntimeError, 'PLANNING_STALLED'):
            graph.invoke(None, config)
        self.assertEqual(len(calls) + len(resumed_calls), 8)
        self.assertEqual(model.calls + resumed_model.calls, 8)
