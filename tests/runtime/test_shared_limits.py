"""Concurrency checks use synthetic handlers only, never targets or models."""
import asyncio
from contextlib import ExitStack
import multiprocessing as mp
import os
from pathlib import Path
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

from decepticon.middleware.roe import RoEGuardrailMiddleware
from decepticon.middleware.shared_limits import sync_gate, async_gate
from decepticon_core.types.roe import MachineEnforcement


def process_worker(root, workspace, active, peak):
    os.environ['MEGATRON_LIMITS_DIR'] = root
    for _ in range(4):
        with sync_gate(workspace, 2):
            with active.get_lock():
                active.value += 1
                peak.value = max(peak.value, active.value)
            time.sleep(.01)
            with active.get_lock(): active.value -= 1


def hold_slot(root, workspace, ready):
    os.environ['MEGATRON_LIMITS_DIR'] = root
    with sync_gate(workspace, 1):
        ready.set()
        time.sleep(30)


class SharedLimitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = str(Path(temporary.name) / 'job-a')
        env = patch.dict(os.environ, {'MEGATRON_LIMITS_DIR':str(Path(temporary.name) / 'locks')})
        env.start()
        self.addCleanup(env.stop)
        self.rules = MachineEnforcement(max_concurrent_connections=2)

    def test_mixed_sync_async_agents_share_one_limit(self):
        active = peak = 0
        counter_lock = threading.Lock()
        def enter():
            nonlocal active, peak
            with counter_lock:
                active += 1
                peak = max(peak, active)
        def leave():
            nonlocal active
            with counter_lock: active -= 1
        def sync_work():
            with RoEGuardrailMiddleware()._sync_gate(self.rules, True, self.workspace):
                enter(); time.sleep(.02); leave()
        async def async_work():
            async with RoEGuardrailMiddleware()._async_gate(self.rules, True, self.workspace):
                enter(); await asyncio.sleep(.02); leave()
        async def run():
            await asyncio.gather(*(async_work() for _ in range(4)), *(asyncio.to_thread(sync_work) for _ in range(4)))
        asyncio.run(run())
        self.assertEqual(peak, 2)
        self.assertEqual(active, 0)

    def test_separate_processes_share_one_limit(self):
        context = mp.get_context('spawn')
        active, peak = context.Value('i', 0), context.Value('i', 0)
        workers = [context.Process(target=process_worker, args=(os.environ['MEGATRON_LIMITS_DIR'], self.workspace, active, peak)) for _ in range(4)]
        try:
            for worker in workers: worker.start()
            for worker in workers:
                worker.join(15)
                self.assertEqual(worker.exitcode, 0)
        finally:
            for worker in workers:
                if worker.is_alive(): worker.kill(); worker.join()
        self.assertEqual(peak.value, 2)

    def test_process_death_releases_slot(self):
        context = mp.get_context('spawn')
        ready = context.Event()
        worker = context.Process(target=hold_slot, args=(os.environ['MEGATRON_LIMITS_DIR'], self.workspace, ready))
        worker.start()
        try:
            self.assertTrue(ready.wait(10))
        finally:
            worker.kill(); worker.join(5)
        async def run():
            async with async_gate(self.workspace, 1): pass
        asyncio.run(asyncio.wait_for(run(), 1))

    def test_cancellation_and_handler_error_release_slots(self):
        async def run():
            async with async_gate(self.workspace, 1):
                waiter = asyncio.create_task(self.wait_then_fail())
                await asyncio.sleep(.03)
                waiter.cancel()
                with self.assertRaises(asyncio.CancelledError): await waiter
            with self.assertRaisesRegex(ValueError, 'handler'):
                async with async_gate(self.workspace, 1): raise ValueError('handler')
            async with async_gate(self.workspace, 1): pass
        asyncio.run(asyncio.wait_for(run(), 2))

    async def wait_then_fail(self):
        async with async_gate(self.workspace, 1): self.fail('cancelled waiter acquired slot')

    def test_jobs_do_not_block_each_other(self):
        with sync_gate(self.workspace, 1), sync_gate(self.workspace + '-other', 1): pass

    def test_missing_workspace_blocks_limited_tool(self):
        with self.assertRaisesRegex(RuntimeError, 'workspace'):
            with RoEGuardrailMiddleware()._sync_gate(self.rules, True): self.fail('allowed')
        with RoEGuardrailMiddleware()._sync_gate(self.rules, False): pass

    def test_dispatch_passes_job_workspace_to_both_gates(self):
        request = types.SimpleNamespace(state={'workspace_path':self.workspace})
        middleware = RoEGuardrailMiddleware()
        decision = types.SimpleNamespace(allow=True)
        with ExitStack() as stack:
            stack.enter_context(patch.object(middleware, '_check_abort', return_value=None))
            stack.enter_context(patch.object(middleware, '_evaluate', return_value=(decision,self.rules,'bash')))
            stack.enter_context(patch.object(middleware, '_record'))
            stack.enter_context(patch.object(middleware, '_pace_wait_seconds', return_value=0))
            with patch.object(middleware, '_sync_gate') as gate:
                self.assertEqual(middleware._dispatch_sync(request, lambda _: 'ok'), 'ok')
                gate.assert_called_once_with(self.rules, True, self.workspace)
            async def handler(_): return 'ok'
            # Real async gate exercises dispatch wiring without a mocked context manager.
            self.assertEqual(asyncio.run(middleware._dispatch_async(request, handler)), 'ok')
