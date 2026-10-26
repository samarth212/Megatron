import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import jobs
import panel
import service


class JobPanelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.a = jobs.create(self.root, 'local-lab', 'job-one')
        self.b = jobs.create(self.root, 'local-lab', 'job-two')
        for module in [panel, service]:
            p = patch.object(module, 'ROOT', self.root)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(panel, 'LOCAL', self.root / '.local')
        p.start()
        self.addCleanup(p.stop)

    def test_panel_reads_only_selected_jobs_state_and_evidence(self):
        jobs.atomic_json(self.a.supervisor/'state.json', {'job_id':self.a.id,'thread_id':'thread-a'})
        (self.a.workspace/'findings').mkdir(parents=True)
        (self.a.workspace/'findings/a.md').write_text('verification_status: verified\n')
        jobs.activate(self.b)
        self.assertEqual(panel.supervisor_state(self.a)['thread_id'], 'thread-a')
        self.assertEqual(panel.supervisor_state(self.b), {})
        self.assertEqual(panel.evidence_counts(self.a)['verified'], 1)
        self.assertEqual(panel.evidence_counts(self.b)['verified'], 0)
        with patch.object(panel, 'service_status', return_value={}), patch.object(panel, 'compose_ps', return_value={}), patch.object(panel, 'agent_activity', return_value={}):
            status = panel.build_status(self.a)
        self.assertEqual(status['active_job'], self.a.id)
        self.assertEqual(len(status['jobs']), 2)

    def test_activity_does_not_adopt_a_foreign_thread(self):
        with patch.object(panel, '_lg', return_value=[{'thread_id':'foreign','values':{'engagement_name':self.b.id}}]) as api:
            activity = panel.agent_activity(self.a.program, self.a)
        self.assertIsNone(activity['thread'])
        self.assertEqual(api.call_count, 1)
        self.assertEqual(api.call_args.kwargs['job'], self.a)

    def test_commands_and_services_are_pinned_to_the_selected_job(self):
        self.assertIn('JOB='+self.a.id, panel.action_command('tick', self.a.program, self.a))
        self.assertEqual(panel.action_command('pause', self.a.program, self.a)[-2:], ['--job',self.a.id])
        new = panel.action_command('new_job', self.a.program, self.a)
        self.assertIn('NEW=1', new)
        self.assertFalse(any(arg.startswith('JOB=') for arg in new))
        one, two = service.service_definition(self.a), service.service_definition(self.b)
        self.assertNotEqual(one['Label'], two['Label'])
        self.assertNotEqual(one['StandardOutPath'], two['StandardOutPath'])
        self.assertEqual(one['ProgramArguments'][-2:], ['--job',self.a.id])
        self.assertEqual(one['EnvironmentVariables']['BB_JOB_ID'], self.a.id)

    def test_panel_refuses_program_switch_inside_a_job(self):
        with patch.object(panel, 'list_programs', return_value=['local-lab','other']), patch.object(panel.threading, 'Thread') as thread:
            code, _ = panel.start_action('configure', 'other', self.a.id)
        self.assertEqual(code, 400)
        thread.assert_not_called()


if __name__ == '__main__':
    unittest.main()
