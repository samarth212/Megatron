from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from worker_version import worker_prefix


class WorkerVersionTests(unittest.TestCase):
    def test_worker_version_changes_with_code_but_not_job_data(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'scripts').mkdir()
            source = root / 'scripts/temporal_jobs.py'
            source.write_text('worker version one')
            first = worker_prefix(root)
            (root / 'jobs.json').write_text('job state')
            self.assertEqual(first, worker_prefix(root))
            source.write_text('worker version two')
            self.assertNotEqual(first, worker_prefix(root))
