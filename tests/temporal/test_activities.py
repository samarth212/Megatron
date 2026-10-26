"""Exercise the actual registered SDK activity without services or models."""
from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
from temporalio.testing import ActivityEnvironment
from temporalio.exceptions import ApplicationError
from orchestration.activities import LaunchActivities
from orchestration.launcher import LaunchBlocked
from orchestration.models import LaunchRequest,LaunchResult,workflow_id


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.env=ActivityEnvironment()
        self.env.info=replace(self.env.info,workflow_id=workflow_id('job-one'))
        self.activities=LaunchActivities(ROOT)
        self.activities.launcher=Mock()

    def test_registered_activity_returns_saved_handles(self):
        result=LaunchResult('job-one',workflow_id('job-one'),str(uuid4()),str(uuid4()))
        self.activities.launcher.launch.return_value=result
        self.assertEqual(self.env.run(self.activities.launch,LaunchRequest('job-one')),result)
        self.activities.launcher.launch.assert_called_once_with('job-one')

    def test_wrong_workflow_never_launches(self):
        with self.assertRaises(ApplicationError) as caught:
            self.env.run(self.activities.launch,LaunchRequest('job-two'))
        self.assertTrue(caught.exception.non_retryable)
        self.activities.launcher.launch.assert_not_called()

    def test_blocked_and_unexpected_errors_are_not_retryable(self):
        for error in [LaunchBlocked('Launch is uncertain'),RuntimeError('secret-provider-output')]:
            self.activities.launcher.launch.side_effect=error
            with self.subTest(error=type(error).__name__),self.assertRaises(ApplicationError) as caught:
                self.env.run(self.activities.launch,LaunchRequest('job-one'))
            self.assertTrue(caught.exception.non_retryable)
            self.assertNotIn('secret-provider-output',str(caught.exception))
