import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import jobs
import supervise


class ControllerIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.original = supervise.JOB
        self.addCleanup(supervise.bind_job, self.original)
        p = patch.object(supervise, 'ROOT', self.root)
        p.start()
        self.addCleanup(p.stop)
        self.a = jobs.create(self.root, 'local-lab', 'job-one')
        self.b = jobs.create(self.root, 'local-lab', 'job-two')

    def test_findings_from_one_job_cannot_complete_another(self):
        for folder in ['report', 'findings']:
            (self.a.workspace / folder).mkdir(parents=True)
        (self.a.workspace / 'report/report.md').write_text('# report')
        (self.a.workspace / 'findings/f.md').write_text('verification_status: verified\n')
        supervise.bind_job(self.a)
        self.assertIsNotNone(supervise.completion())
        supervise.bind_job(self.b)
        self.assertIsNone(supervise.completion())
        # A redirected directory cannot borrow another job's reports either.
        self.b.workspace.mkdir(parents=True)
        (self.b.workspace / 'report').symlink_to(self.a.workspace / 'report')
        (self.b.workspace / 'findings').symlink_to(self.a.workspace / 'findings')
        self.assertIsNone(supervise.completion())

    def test_state_and_handles_survive_selection_changes_without_crossing_jobs(self):
        supervise.bind_job(self.a)
        supervise.save({'phase':'monitoring','thread_id':'thread-a','run_id':'run-a','session_id':'session-a'})
        jobs.activate(self.b)
        self.assertEqual(supervise.load()['thread_id'], 'thread-a')
        self.assertEqual(supervise.API, self.a.api)
        supervise.bind_job(self.b)
        self.assertEqual(supervise.load()['phase'], 'ready')
        supervise.save({'phase':'paused','thread_id':'thread-b','run_id':'run-b'})
        supervise.bind_job(self.a)
        restored = supervise.load()
        self.assertEqual((restored['thread_id'], restored['run_id'], restored['session_id']), ('thread-a','run-a','session-a'))
        jobs.atomic_json(self.b.supervisor / 'state.json', restored)
        supervise.bind_job(self.b)
        with self.assertRaises(ValueError):
            supervise.load()

    def test_pause_only_cancels_selected_jobs_runs(self):
        supervise.bind_job(self.a)
        rows = [{'thread_id':'a','values':{'engagement_name':self.a.id}},
                {'thread_id':'b','values':{'engagement_name':self.b.id}}]
        def api(path, body=None):
            if path == '/threads/search': return rows
            if path == '/threads/a/runs?limit=20': return [{'status':'running','run_id':'run-a'}]
            if '/a/runs/run-a/cancel?' in path: return None
            raise AssertionError('unexpected cross-job call: ' + path)
        with patch.object(supervise, 'api', side_effect=api) as calls:
            supervise.cancel_active()
        self.assertEqual(calls.call_count, 3)

    def test_controller_control_files_are_separate(self):
        jobs.atomic_json(self.a.supervisor / 'control.json', {'action':'pause','job_id':self.a.id})
        supervise.bind_job(self.b)
        with patch.object(supervise, 'snapshot', return_value={'thread_id':None,'status':'not_started'}), patch.object(supervise, 'check'), patch.object(supervise, 'turn'), patch.object(supervise, 'save'):
            supervise.tick({'phase':'ready'}, force=True)
        self.assertTrue((self.a.supervisor / 'control.json').exists())
        self.assertFalse((self.b.supervisor / 'control.json').exists())


if __name__ == '__main__':
    unittest.main()
