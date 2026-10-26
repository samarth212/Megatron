"""Run inside the pinned image with ADAPTER_TESTS=1; no network needed."""
import asyncio
import inspect
import os
import sys
import types
import unittest
from unittest.mock import AsyncMock,patch


@unittest.skipUnless(os.environ.get('ADAPTER_TESTS')=='1','Requires the pinned Decepticon image')
class AdapterBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0,'/adapter')
        import control
        cls.control=control

    def test_launcher_has_no_model_supplied_target_arguments(self):
        self.assertEqual(list(inspect.signature(self.control.decepticon_start_engagement).parameters),[])

    def test_launcher_reuses_existing_thread(self):
        fake=types.SimpleNamespace(list_engagements=AsyncMock(return_value=[types.SimpleNamespace(engagement_name='local-lab',thread_id='same',status='busy')]),start=AsyncMock())
        with patch.object(self.control,'client',fake),patch.object(self.control,'launch_lock',asyncio.Lock()):
            result=asyncio.run(self.control.decepticon_start_engagement())
        self.assertEqual(result['thread_id'],'same');fake.start.assert_not_called()

    def test_duplicate_threads_require_review(self):
        rows=[types.SimpleNamespace(engagement_name='local-lab',thread_id=str(i),status='idle') for i in range(2)]
        fake=types.SimpleNamespace(list_engagements=AsyncMock(return_value=rows),start=AsyncMock())
        with patch.object(self.control,'client',fake),patch.object(self.control,'launch_lock',asyncio.Lock()):
            with self.assertRaisesRegex(ValueError,'Duplicate'):asyncio.run(self.control.decepticon_start_engagement())
        fake.start.assert_not_called()

    def test_other_busy_engagement_blocks_new_launch(self):
        rows=[types.SimpleNamespace(engagement_name='other',thread_id='foreign',status='busy')]
        fake=types.SimpleNamespace(list_engagements=AsyncMock(return_value=rows),start=AsyncMock())
        with patch.object(self.control,'client',fake),patch.object(self.control,'launch_lock',asyncio.Lock()):
            with self.assertRaisesRegex(ValueError,'Another engagement'):asyncio.run(self.control.decepticon_start_engagement())
        fake.start.assert_not_called()

    def test_new_launch_keeps_operator_scope_and_pinned_workflow(self):
        saved={'thread_id':'fixture-thread','run_id':'fixture-run','engagement_name':'local-lab'}
        fake=types.SimpleNamespace(list_engagements=AsyncMock(return_value=[]),
            start=AsyncMock(return_value=types.SimpleNamespace(model_dump=lambda:saved)))
        with patch.object(self.control,'client',fake),patch.object(self.control,'launch_lock',asyncio.Lock()),patch.object(self.control.Path,'read_text',return_value='synthetic authorized lab scope'):
            result=asyncio.run(self.control.decepticon_start_engagement())
        self.assertEqual(result,saved)
        options=fake.start.await_args.kwargs
        self.assertEqual(options['targets'],['http://lab'])
        self.assertEqual(options['engagement_name'],'local-lab')
        self.assertEqual((options['workflow_id'],options['workflow_version']),('bug-bounty','2'))
        self.assertIn('synthetic authorized lab scope',options['instruction'])
