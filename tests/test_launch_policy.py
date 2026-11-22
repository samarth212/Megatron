import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import jobs
from launch_policy import LaunchError, validate
from launch_fixture import provision


class LaunchPolicyTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.program,self.profile=provision(self.root)

    def test_valid_selection_has_no_side_effects_or_global_provider_changes(self):
        original=(self.root/'.local/secrets/provider.json').read_bytes()
        result=validate(self.root,'fixture','fixture-glm')
        self.assertEqual(result['provider']['model'],'fixture-glm')
        self.assertFalse((self.root/'.local/jobs').exists())
        self.assertEqual(original,(self.root/'.local/secrets/provider.json').read_bytes())

    def test_expired_and_future_windows_fail_without_jobs(self):
        for dates in [('2000-01-01','2000-01-02'),('2999-01-01','2999-01-02')]:
            self.program['window']=dict(zip(['start','end'],dates))
            jobs.atomic_json(self.root/'programs/fixture/program.json',self.program)
            with self.assertRaises(LaunchError) as caught:validate(self.root,'fixture')
            self.assertEqual(caught.exception.code,'AUTHORIZATION_WINDOW')
        self.assertFalse((self.root/'.local/jobs').exists())

    def test_model_and_budget_mismatches_fail(self):
        with self.assertRaises(LaunchError):validate(self.root,'fixture','other-model')
        self.profile['limits']['max_model_calls']=51
        jobs.atomic_json(self.root/'.local/launch-profiles/fixture.json',self.profile)
        with self.assertRaises(LaunchError) as caught:validate(self.root,'fixture')
        self.assertEqual(caught.exception.code,'LIMIT_POLICY')

    def test_google_profile_allows_research_scale_budgets(self):
        self.program['targets']=['google-readonly.test']
        self.program['out_of_scope']=['appspot.com']
        self.profile['gateway']='google-readonly';self.profile['public_key']=None
        self.profile['limits'].update(max_model_calls=400,max_target_requests=600,
            max_seconds=14400,stall_seconds=900,poll_seconds=15)
        jobs.atomic_json(self.root/'programs/fixture/program.json',self.program)
        jobs.atomic_json(self.root/'.local/launch-profiles/fixture.json',self.profile)
        result=validate(self.root,'fixture')
        self.assertEqual(result['profile']['limits']['max_model_calls'],400)
        self.profile['limits']['max_model_calls']=401
        jobs.atomic_json(self.root/'.local/launch-profiles/fixture.json',self.profile)
        with self.assertRaises(LaunchError) as caught:validate(self.root,'fixture')
        self.assertEqual(caught.exception.code,'LIMIT_POLICY')

    def test_policy_fingerprint_detects_scope_changes(self):
        first=validate(self.root,'fixture')['fingerprint']
        (self.root/'programs/fixture/scope.md').write_text('Changed operator scope')
        self.assertNotEqual(first,validate(self.root,'fixture')['fingerprint'])

    def test_privileged_browser_key_is_rejected(self):
        self.profile['public_key']='sb_secret_synthetic'
        jobs.atomic_json(self.root/'.local/launch-profiles/fixture.json',self.profile)
        with self.assertRaises(LaunchError) as caught:validate(self.root,'fixture')
        self.assertEqual(caught.exception.code,'PUBLIC_CONFIG')

    def test_45_minute_duration_does_not_increase_request_caps(self):
        self.profile['limits']['max_seconds']=2700
        jobs.atomic_json(self.root/'.local/launch-profiles/fixture.json',self.profile)
        result=validate(self.root,'fixture')
        self.assertEqual(result['profile']['limits']['max_seconds'],2700)
        self.assertEqual(result['profile']['limits']['max_model_calls'],50)
        self.profile['limits']['max_seconds']=2701
        jobs.atomic_json(self.root/'.local/launch-profiles/fixture.json',self.profile)
        with self.assertRaises(LaunchError):validate(self.root,'fixture')
