import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import jobs


class JobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_same_program_gets_distinct_paths_ports_and_engagements(self):
        a = jobs.create(self.root, 'local-lab')
        b = jobs.create(self.root, 'local-lab')
        self.assertNotEqual(a.workspace, b.workspace)
        self.assertNotEqual(a.engagement, b.engagement)
        self.assertFalse(set(a.ports.values()) & set(b.ports.values()))
        self.assertNotEqual(a.project, b.project)
        with jobs.lock(a, 'controller', blocking=False):
            with jobs.lock(b, 'controller', blocking=False):
                with self.assertRaises(BlockingIOError):
                    with jobs.lock(a, 'controller', blocking=False):
                        pass

    def test_explicit_job_stays_selected_when_active_job_changes(self):
        a = jobs.create(self.root, 'one', 'job-one')
        b = jobs.create(self.root, 'two', 'job-two')
        jobs.activate(a)
        self.assertEqual(jobs.selected(self.root), a)
        jobs.activate(b)
        self.assertEqual(jobs.selected(self.root), b)
        self.assertEqual(jobs.selected(self.root, a.id), a)
        with patch.dict(os.environ, {'BB_JOB_ID': a.id}):
            self.assertEqual(jobs.selected(self.root), a)

    def test_missing_explicit_job_never_falls_back(self):
        a = jobs.create(self.root, 'one', 'job-one')
        jobs.activate(a)
        with self.assertRaises(FileNotFoundError):
            jobs.selected(self.root, 'job-missing')

    def test_existing_job_cannot_be_reassigned(self):
        jobs.create(self.root, 'one', 'job-one')
        with self.assertRaises(FileExistsError):
            jobs.create(self.root, 'two', 'job-one')
        self.assertEqual(jobs.load(self.root, 'job-one').program, 'one')

    def test_unsafe_ids_symlinks_and_changed_identity_are_rejected(self):
        for value in ['../other', '/tmp/job', 'a/b', 'UPPER', 'a', 'job-one/']:
            with self.assertRaises(ValueError):
                jobs.create(self.root, 'one', value)
        a = jobs.create(self.root, 'one', 'job-one')
        (a.directory.parent / 'job-link').symlink_to(a.directory)
        with self.assertRaises(ValueError):
            jobs.load(self.root, 'job-link')
        data = json.loads((a.directory / 'job.json').read_text())
        data['id'] = 'job-other'
        jobs.atomic_json(a.directory / 'job.json', data)
        with self.assertRaises(ValueError):
            jobs.load(self.root, a.id)

    def test_legacy_installation_is_read_without_moving_data(self):
        path = self.root / '.local/program'
        path.parent.mkdir()
        path.write_text('old-program')
        old = jobs.selected(self.root)
        self.assertIsNone(old.id)
        self.assertEqual(old.workspace, self.root / '.local/engagement')
        new = jobs.create(self.root, 'new-program')
        jobs.activate(new)
        self.assertEqual(path.read_text(), 'old-program')
        self.assertEqual(jobs.selected(self.root), new)


    def test_compose_override_is_scoped_and_rejects_symlinks(self):
        a=jobs.create(self.root,'local-lab','job-one')
        b=jobs.create(self.root,'local-lab','job-two')
        override=a.directory/'compose.override.yaml'
        override.write_text('services: {}\n')
        self.assertIn(str(override),jobs.compose(a))
        self.assertNotIn(str(override),jobs.compose(b))
        override.unlink();override.symlink_to(self.root/'outside.yaml')
        with self.assertRaises(ValueError):jobs.compose(a)


if __name__ == '__main__':
    unittest.main()
