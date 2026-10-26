from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from completion import saved_completion


class CompletionTests(unittest.TestCase):
    def test_saved_markers_are_scoped_and_unverified_is_incomplete(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);one,two=root/'one',root/'two'
            (one/'report').mkdir(parents=True);(one/'findings').mkdir()
            (one/'report/draft.md').write_text('Scripted test fixture')
            finding=one/'findings/FIND-001.md';finding.write_text('verification_status: hypothesis\n')
            self.assertIsNone(saved_completion(root,one));self.assertIsNone(saved_completion(root,two))
            finding.write_text('verification_status: verified\n')
            self.assertEqual(saved_completion(root,one)['verified'],['one/findings/FIND-001.md'])
            self.assertIsNone(saved_completion(root,two))
