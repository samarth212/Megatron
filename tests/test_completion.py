from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from completion import saved_completion,verified_marker


class CompletionTests(unittest.TestCase):
    def test_quoted_canonical_markers_and_body_text_are_distinguished(self):
        self.assertTrue(verified_marker('---\n"verification_status": "verified"\n---\nFixture'))
        self.assertFalse(verified_marker('---\n"verification_status": "unverified"\n---\nverification_status: verified\n'))
        self.assertFalse(verified_marker('---\nverification_status: unverified\nverification_status: verified\n---\n'))
        self.assertFalse(verified_marker('---\nverification_status: verified\n'))
        self.assertFalse(verified_marker('---\nexample:\n  verification_status: verified\n---\n'))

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
            finding.write_text('---\n"verification_status": "verified"\n---\nScripted fixture\n')
            self.assertEqual(saved_completion(root,one)['verified'],['one/findings/FIND-001.md'])
