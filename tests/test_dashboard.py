"""Operator API fixtures: no Docker, provider calls or target requests."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import jobs
from launch_fixture import provision
from launch_policy import validate
from dashboard import catalog, reports, reviews
from dashboard.catalog import DashboardError
from dashboard.api import DashboardAPI
from dashboard.storage import read_owned, tail_events


def report_fixture(job):
    body = '# Synthetic assessment\n\nNo actual vulnerability claim.'
    draft = {'kind': 'assessment_report', 'title': 'Synthetic assessment', 'body': body, 'metadata': {}}
    revision = {'revision': 1, 'relative_path': 'report/security-assessment-report.md',
        'markdown_sha256': sha256(body.encode()).hexdigest(), 'draft': draft}
    path = job.workspace/revision['relative_path'];path.parent.mkdir(parents=True,exist_ok=True);path.write_text(body)
    jobs.atomic_json(job.workspace/'plan/artifact-registry.json', {'artifacts': {'report-one': {
        'label': 'REPORT-01', 'draft': draft, 'revisions': [revision]}}})
    return reports.reports(job)['report']


class DashboardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root = Path(tmp.name)
        provision(self.root)
        self.targets = {'seedmoney': {'id':'seedmoney','name':'SeedMoney','program':'fixture'}}
        p = patch.dict(catalog.TARGETS, self.targets, clear=True);p.start();self.addCleanup(p.stop)
        self.job = jobs.create(self.root, 'fixture', 'job-one')
        self.state = {'phase': 'ready_for_review'}
        self.spawn = Mock(return_value=SimpleNamespace(pid=12345))
        self.stop = Mock(return_value=(200, {'job_id':self.job.id,'status':'stop_requested'}))
        self.api = DashboardAPI(self.root, lambda _: self.state, self.stop, self.spawn)

    def test_catalog_has_no_provider_secrets(self):
        _, data = self.api.dispatch('GET', '/api/dashboard/catalog')
        text = json.dumps(data)
        self.assertNotIn('synthetic-secret-key', text);self.assertNotIn('provider.invalid', text)
        self.assertTrue(data['targets'][0]['available'])

    def test_double_start_uses_one_process_and_one_request(self):
        payload = {'request_id':'request-one','target':'seedmoney','approved':True,
            'policy':validate(self.root, 'fixture')['fingerprint']}
        first = self.api.dispatch('POST','/api/dashboard/launches',payload)
        second = self.api.dispatch('POST','/api/dashboard/launches',payload)
        self.assertEqual(first,second);self.assertEqual(self.spawn.call_count,1)
        arguments = self.spawn.call_args.args[0]
        self.assertIn('--policy-sha256',arguments);self.assertIn('scripts/start.py',arguments)
        self.assertTrue(self.spawn.call_args.kwargs['start_new_session'])

    def test_unapproved_unknown_and_changed_policy_never_spawn(self):
        base = {'request_id':'request-one','target':'seedmoney','approved':True,'policy':'a'*64}
        for change in [{'approved':False},{'target':'other'},{'policy':'b'*64},{'command':'anything'}]:
            with self.subTest(change=change),self.assertRaises(DashboardError):
                self.api.dispatch('POST','/api/dashboard/launches',{**base,**change})
        self.spawn.assert_not_called()

    def test_target_is_checked_for_every_job(self):
        other = jobs.create(self.root, 'local-lab', 'job-other')
        with self.assertRaises(DashboardError):self.api.dispatch('GET',f'/api/dashboard/jobs/{other.id}')

    def test_stop_targets_only_selected_job(self):
        self.state['phase']='waiting'
        self.api.dispatch('POST',f'/api/dashboard/jobs/{self.job.id}/stop',{'job_id':self.job.id,'workflow_id':'megatron-launch-'+self.job.id})
        self.stop.assert_called_once_with(self.job)

    def test_review_is_revision_bound_and_repeated_save_is_idempotent(self):
        report = report_fixture(self.job)
        payload = {'decision':'approved','notes':'','report_id':report['id'],
            'revision':report['revision'],'sha256':report['sha256']}
        one = self.api.dispatch('POST',f'/api/dashboard/jobs/{self.job.id}/reviews',payload)[1]
        two = self.api.dispatch('POST',f'/api/dashboard/jobs/{self.job.id}/reviews',payload)[1]
        self.assertEqual(one,two);self.assertEqual(len(reviews.history(self.job)),1)
        with self.assertRaises(DashboardError):
            self.api.dispatch('POST',f'/api/dashboard/jobs/{self.job.id}/reviews',{**payload,'sha256':'old'})

    def test_live_report_cannot_be_approved_and_rejection_needs_notes(self):
        report=report_fixture(self.job)
        payload={'decision':'approved','notes':'','report_id':report['id'],'revision':1,'sha256':report['sha256']}
        self.state['phase']='waiting'
        with self.assertRaises(DashboardError):self.api.dispatch('POST',f'/api/dashboard/jobs/{self.job.id}/reviews',payload)
        self.state['phase']='ready_for_review'
        with self.assertRaises(DashboardError):self.api.dispatch('POST',f'/api/dashboard/jobs/{self.job.id}/reviews',{**payload,'decision':'rejected'})

    def test_changed_report_is_not_displayed_or_approved(self):
        report_fixture(self.job)
        (self.job.workspace/'report/security-assessment-report.md').write_text('changed')
        result=reports.reports(self.job)
        self.assertIsNone(result['report']);self.assertEqual(result['report_error']['code'],'REPORT_CHANGED')

    def test_traversal_symlink_large_files_and_partial_events(self):
        (self.root/'safe').write_text('safe')
        (self.root/'link').symlink_to(self.root/'safe')
        for name in ['../outside','link']:
            with self.assertRaises(DashboardError):read_owned(self.root,name)
        with self.assertRaises(DashboardError):read_owned(self.root,'safe',maximum=2)
        (self.root/'events').write_text('{"type":"one"}\n{"type":')
        self.assertEqual(tail_events(self.root,'events'),[{'type':'one'}])

    def test_policy_pin_is_checked_again_inside_the_launcher(self):
        from start import launch, LaunchError
        from test_start import FakeActions
        FakeActions.calls=[]
        with self.assertRaises(LaunchError) as caught:
            launch(self.root,program='fixture',approved=True,request_id='changed-policy',
                policy_sha256='0'*64,actions_factory=FakeActions,emit=lambda _:None)
        self.assertEqual(caught.exception.code,'POLICY_CHANGED')
        self.assertEqual(FakeActions.calls,[])
        self.assertEqual(len(list((self.root/'.local/jobs').glob('*/job.json'))),1)

    def test_bad_registry_and_symlink_workspace_are_explicit_failures(self):
        report_fixture(self.job)
        (self.job.workspace/'plan/artifact-registry.json').write_text('invalid json')
        with self.assertRaisesRegex(DashboardError,'registry needs attention'):
            reports.reports(self.job)
        (self.root/'outside').mkdir()
        (self.root/'linked-root').symlink_to(self.root/'outside',target_is_directory=True)
        with self.assertRaises(DashboardError):read_owned(self.root/'linked-root','anything')

    def test_scope_completion_and_unavailable_status_remain_distinct(self):
        self.state['phase']='completed_scope'
        done=self.api.dispatch('GET',f'/api/dashboard/jobs/{self.job.id}')[1]
        self.assertTrue(done['terminal']);self.assertEqual(done['step'],'review')
        self.api.jobs.cache.clear();self.state['phase']='unavailable'
        unknown=self.api.dispatch('GET',f'/api/dashboard/jobs/{self.job.id}')[1]
        self.assertFalse(unknown['terminal']);self.assertFalse(unknown['can_stop'])
        self.assertEqual(unknown['temporal_status'],'Status unavailable')

    def test_verifier_proof_is_hash_pinned_and_cannot_read_other_paths(self):
        content='Synthetic positive control; synthetic negative control.'
        path=self.job.workspace/'findings/evidence/controls.txt';path.parent.mkdir(parents=True,exist_ok=True);path.write_text(content)
        report_fixture(self.job)
        registry_path=self.job.workspace/'plan/artifact-registry.json'
        registry=json.loads(registry_path.read_text())
        report=json.loads(json.dumps(registry['artifacts']['report-one']))
        report['revisions'][0]['draft']['kind']='finding'
        report['revisions'][0]['relative_path']='findings/synthetic-finding.md'
        (self.job.workspace/'findings/synthetic-finding.md').write_text(report['draft']['body'])
        report['revisions'][0]['author']={'role':'finding_verifier'}
        report['revisions'][0]['draft']['metadata']={'verified_evidence_hashes':{
            'findings/evidence/controls.txt':sha256(content.encode()).hexdigest(),
            '../../secrets/provider.json':'not-allowed'}}
        report['draft']=report['revisions'][0]['draft']
        registry['artifacts']['finding-one']=report
        jobs.atomic_json(registry_path,registry)
        proof=reports.proof_index(self.job,'finding-one')
        self.assertEqual(len(proof),1)
        self.assertEqual(reports.proof(self.job,'finding-one',proof[0]['id'])['content'],content)
        path.write_text('changed after verification')
        with self.assertRaisesRegex(DashboardError,'differs from the verifier'):
            reports.proof(self.job,'finding-one',proof[0]['id'])

    def test_missing_assessment_retains_findings_and_blocks_approval(self):
        report=report_fixture(self.job)
        (self.job.workspace/'report/security-assessment-report.md').unlink()
        result=reports.reports(self.job)
        self.assertIsNone(result['report']);self.assertEqual(result['report_error']['code'],'ARTIFACT_UNAVAILABLE')
        with self.assertRaises(DashboardError):
            reviews.decide(self.job,{'decision':'approved','notes':'','report_id':report['id'],
                'revision':report['revision'],'sha256':report['sha256']},self.state)

    def test_unstarted_job_is_not_running_and_cannot_be_stopped(self):
        self.state['phase']='not_started'
        view=self.api.dispatch('GET',f'/api/dashboard/jobs/{self.job.id}')[1]
        self.assertEqual(view['temporal_status'],'Not started')
        self.assertFalse(view['can_stop'])
        with self.assertRaises(DashboardError):
            self.api.dispatch('POST',f'/api/dashboard/jobs/{self.job.id}/stop',
                {'job_id':self.job.id,'workflow_id':'megatron-launch-'+self.job.id})
        self.stop.assert_not_called()

    def test_browsing_history_and_job_details_never_launches_a_job(self):
        self.api.dispatch('GET','/api/dashboard/jobs')
        self.api.dispatch('GET',f'/api/dashboard/jobs/{self.job.id}')
        self.api.dispatch('GET',f'/api/dashboard/jobs/{self.job.id}/reports')
        self.spawn.assert_not_called();self.stop.assert_not_called()

    def test_stop_rejects_confirmation_for_a_different_job(self):
        self.state['phase']='waiting'
        with self.assertRaises(DashboardError):
            self.api.dispatch('POST',f'/api/dashboard/jobs/{self.job.id}/stop',
                {'job_id':'job-other','workflow_id':'megatron-launch-job-other'})
        self.stop.assert_not_called()

    def test_foreign_workflow_status_never_enables_stopping(self):
        self.state.update(phase='waiting',job_id='job-other',workflow_id='megatron-launch-job-other')
        view=self.api.dispatch('GET',f'/api/dashboard/jobs/{self.job.id}')[1]
        self.assertEqual(view['phase'],'unavailable');self.assertFalse(view['can_stop'])
        with self.assertRaises(DashboardError):
            self.api.dispatch('POST',f'/api/dashboard/jobs/{self.job.id}/stop',
                {'job_id':self.job.id,'workflow_id':'megatron-launch-'+self.job.id})
        self.stop.assert_not_called()

    def test_native_not_started_response_is_not_a_successful_stop(self):
        self.state['phase']='waiting'
        self.stop.return_value=(200,{'output':json.dumps({'job_id':self.job.id,'status':'not_started','phase':'not_started'})})
        with self.assertRaises(DashboardError):
            self.api.dispatch('POST',f'/api/dashboard/jobs/{self.job.id}/stop',
                {'job_id':self.job.id,'workflow_id':'megatron-launch-'+self.job.id})

    def test_status_started_before_stop_cannot_repopulate_invalidated_cache(self):
        import threading
        started=threading.Event();release=threading.Event()
        def delayed(job):
            started.set();release.wait(timeout=3)
            return {'phase':'waiting','job_id':job.id}
        self.api.jobs.workflow=delayed
        thread=threading.Thread(target=self.api.jobs.detail,args=(self.job.id,))
        thread.start();self.assertTrue(started.wait(timeout=2))
        self.api.jobs.invalidate(self.job.id);release.set();thread.join(timeout=3)
        self.assertFalse(thread.is_alive());self.assertNotIn(self.job.id,self.api.jobs.cache)
