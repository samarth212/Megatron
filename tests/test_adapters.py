"""Run inside the pinned agent image with ADAPTER_TESTS=1; no network needed."""
import asyncio
import inspect
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock,patch

@unittest.skipUnless(os.environ.get('ADAPTER_TESTS')=='1','Requires the pinned Decepticon image')
class AdapterBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0,'/adapter')
        import artifacts,control
        cls.artifacts=artifacts;cls.control=control

    def test_artifact_traversal_and_symlink_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp); (root/'report.md').write_text('local report')
            (root/'escape').symlink_to('/etc/passwd')
            with patch.object(self.artifacts,'ROOT',root):
                for name in ['../etc/passwd','/etc/passwd','escape']:
                    with self.assertRaises(ValueError):self.artifacts.read_artifact(name)
                self.assertEqual(self.artifacts.read_artifact('report.md')['text'],'local report')

    def test_artifacts_can_be_read_completely_in_chunks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp);content='evidence'*10000;(root/'proof.txt').write_text(content)
            with patch.object(self.artifacts,'ROOT',root):
                offset=0;pieces=[]
                while offset is not None:
                    result=self.artifacts.read_artifact('proof.txt',offset=offset,max_chars=1000)
                    pieces.append(result['text']);offset=result['next_offset']
            self.assertEqual(''.join(pieces),content)

    def test_launcher_has_no_model_supplied_target_arguments(self):
        self.assertEqual(list(inspect.signature(self.control.decepticon_start_engagement).parameters),[])

    def test_launcher_reuses_existing_thread(self):
        fake=types.SimpleNamespace(list_engagements=AsyncMock(return_value=[types.SimpleNamespace(engagement_name='local-lab',thread_id='same',status='busy')]),start=AsyncMock())
        with patch.object(self.control,'client',fake),patch.object(self.control,'launch_lock',asyncio.Lock()):
            result=asyncio.run(self.control.decepticon_start_engagement())
        self.assertEqual(result['thread_id'],'same');fake.start.assert_not_called()

    def test_active_run_does_not_queue_reminders(self):
        fake=types.SimpleNamespace(latest_run=AsyncMock(return_value={'status':'running'}),send_message=AsyncMock())
        with patch.object(self.control,'client',fake),patch.object(self.control,'selected_thread_state',AsyncMock()):
            result=asyncio.run(self.control.decepticon_send_message('same','continue'))
        self.assertEqual(result['status'],'running');fake.send_message.assert_not_called()

    def test_model_override_is_rejected(self):
        with patch.object(self.control,'selected_thread_state',AsyncMock()):
            with self.assertRaises(ValueError): asyncio.run(self.control.decepticon_send_message('same','/model other'))

if __name__=='__main__': unittest.main()
