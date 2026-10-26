import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'scripts'))
import supervise

class SupervisorRecoveryTests(unittest.TestCase):
    def setUp(self):
        # Tests describe local-lab threads; pin the program regardless of
        # which live program the workspace is currently configured for.
        patcher=patch.object(supervise,'PROGRAM','local-lab')
        patcher.start();self.addCleanup(patcher.stop)

    def test_active_investigation_does_not_trigger_another_model_turn(self):
        state={'phase':'monitoring','next_tick':0}
        snap={'thread_id':'existing','status':'running','messages':4}
        with patch.object(supervise,'snapshot',return_value=snap),patch.object(supervise,'save'),patch.object(supervise,'turn') as turn:
            supervise.tick(state)
        turn.assert_not_called()
        self.assertEqual(state['thread_id'],'existing')

    def test_live_child_is_observed_after_controller_restart(self):
        state={'phase':'supervising','opencode_pid':123,'next_tick':0}
        with patch.object(supervise,'previous_process_alive',return_value=True),patch.object(supervise,'snapshot') as snapshot:
            supervise.tick(state)
        snapshot.assert_not_called()

    def test_isolation_failure_cancels_and_pauses(self):
        state={'phase':'ready','next_tick':0}
        with patch.object(supervise,'snapshot',return_value={'thread_id':None,'status':'not_started'}),patch.object(supervise,'completion',return_value=None),patch.object(supervise,'check',side_effect=AssertionError('Lab network has external routing')),patch.object(supervise,'cancel_active') as cancel,patch.object(supervise,'pause') as pause,patch.object(supervise,'turn') as turn:
            supervise.tick(state,force=True)
        cancel.assert_called_once();pause.assert_called_once();turn.assert_not_called()

    def test_outage_uses_backoff_without_starting_work(self):
        state={'phase':'ready','next_tick':0}
        with patch.object(supervise,'snapshot',side_effect=OSError('connection refused')),patch.object(supervise,'save'),patch.object(supervise,'turn') as turn:
            supervise.tick(state,force=True)
            first=state['next_tick']
            supervise.tick(state,force=True)
        self.assertEqual(state['phase'],'retry_wait')
        self.assertGreater(state['next_tick'],first)
        turn.assert_not_called()

    def test_multiple_local_engagements_are_rejected(self):
        rows=[{'thread_id':str(i),'status':'idle','values':{'engagement_name':'local-lab'}} for i in range(2)]
        with patch.object(supervise,'api',return_value=rows):
            with self.assertRaisesRegex(ValueError,'Multiple engagements'): supervise.snapshot()

    def test_null_values_row_resolves_through_state_endpoint(self):
        rows=[{'thread_id':'t1','status':'busy','values':None}]
        def fake(path,body=None):
            if path=='/threads/search': return rows
            if path=='/threads/t1/state': return {'values':{'engagement_name':'local-lab','messages':[1,2,3]},'tasks':[]}
            if path.startswith('/threads/t1/runs'): return [{'status':'running','run_id':'r1'}]
            raise AssertionError(path)
        with patch.object(supervise,'api',side_effect=fake):
            snap=supervise.snapshot()
        self.assertEqual(snap['thread_id'],'t1');self.assertEqual(snap['status'],'running')
        self.assertEqual(snap['messages'],3)

    def test_foreign_active_thread_is_not_adopted(self):
        rows=[{'thread_id':'t1','status':'busy','values':None},
              {'thread_id':'t2','status':'error','values':{'engagement_name':'local-lab-acceptance'}}]
        def fake(path,body=None):
            if path=='/threads/search': return rows
            return {'values':{'engagement_name':'someone-else'},'tasks':[]}
        with patch.object(supervise,'api',side_effect=fake):
            self.assertEqual(supervise.snapshot()['status'],'not_started')

    def test_idle_thread_with_null_values_is_still_recognized(self):
        """A finished engagement reports status=error, so hydration cannot key on 'busy'."""
        rows=[{'thread_id':'t1','status':'error','values':None}]
        def fake(path,body=None):
            if path=='/threads/search': return rows
            if path=='/threads/t1/state': return {'values':{'engagement_name':'local-lab','messages':[1]},'tasks':[]}
            if path.startswith('/threads/t1/runs'): return [{'status':'error','run_id':'r1'}]
            raise AssertionError(path)
        with patch.object(supervise,'api',side_effect=fake):
            snap=supervise.snapshot()
        self.assertEqual(snap['thread_id'],'t1');self.assertEqual(snap['status'],'error')

    def test_saved_evidence_completes_without_a_model_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp);(root/'.local/engagement/report').mkdir(parents=True)
            (root/'.local/engagement/findings').mkdir(parents=True)
            (root/'.local/engagement/report/r.md').write_text('# report')
            (root/'.local/engagement/findings/f.md').write_text('---\nverification_status: verified\n---\n')
            with patch.object(supervise,'ROOT',root),patch.object(supervise,'WORKSPACE',root/'.local/engagement'):
                done=supervise.completion()
        self.assertIsNotNone(done);self.assertEqual(len(done['reports']),1);self.assertEqual(len(done['verified']),1)

    def test_unverified_finding_does_not_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp);(root/'.local/engagement/report').mkdir(parents=True)
            (root/'.local/engagement/findings').mkdir(parents=True)
            (root/'.local/engagement/report/r.md').write_text('# report')
            (root/'.local/engagement/findings/f.md').write_text('---\nverification_status: unverified\n---\n')
            with patch.object(supervise,'ROOT',root),patch.object(supervise,'WORKSPACE',root/'.local/engagement'):
                self.assertIsNone(supervise.completion())

    def test_completion_is_reached_before_the_progress_kill_switch(self):
        state={'phase':'monitoring','next_tick':0,'last_progress':0,'failures':0}
        snap={'thread_id':'existing','status':'error','messages':4}
        done={'reports':['a.md'],'verified':['b.md']}
        with patch.object(supervise,'snapshot',return_value=snap),patch.object(supervise,'completion',return_value=done),patch.object(supervise,'save'),patch.object(supervise,'_notify'),patch.object(supervise,'cancel_active') as cancel,patch.object(supervise,'turn') as turn:
            supervise.tick(state,force=True)
        self.assertEqual(state['phase'],'report_review')
        turn.assert_not_called();cancel.assert_not_called()

    def test_unexpected_error_backs_off_instead_of_dying(self):
        state={'phase':'ready','next_tick':0,'failures':0}
        with patch.object(supervise,'snapshot',side_effect=AttributeError("'NoneType' object has no attribute 'get'")),patch.object(supervise,'save'),patch.object(supervise,'turn') as turn:
            supervise.tick(state,force=True)
        self.assertEqual(state['phase'],'retry_wait');self.assertEqual(state['failures'],1)
        turn.assert_not_called()

    def test_atomic_state_roundtrip_preserves_handles(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(supervise,'STATE',pathlib.Path(tmp)/'state.json'):
            supervise.save({'phase':'monitoring','thread_id':'same-thread','session_id':'same-session'})
            restored=supervise.load()
            self.assertEqual(restored['thread_id'],'same-thread')
            self.assertEqual(restored['session_id'],'same-session')

if __name__=='__main__': unittest.main()
