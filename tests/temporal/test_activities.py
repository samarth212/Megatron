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


class MonitorActivityTests(unittest.TestCase):
    def setUp(self):
        from orchestration.activities import MonitorActivities
        self.env=ActivityEnvironment()
        self.env.info=replace(self.env.info,workflow_id=workflow_id('job-one'))
        self.activities=MonitorActivities(ROOT);self.activities.monitor=Mock()
        self.handles=LaunchResult('job-one',workflow_id('job-one'),str(uuid4()),str(uuid4()))

    def test_returns_snapshot_and_targeted_stop_result(self):
        from orchestration.models import RunSnapshot,StopResult
        snapshot=RunSnapshot('running','a'*64)
        self.activities.monitor.poll.return_value=snapshot
        self.activities.monitor.stop.return_value=StopResult(True)
        self.assertEqual(self.env.run(self.activities.poll,self.handles),snapshot)
        self.assertTrue(self.env.run(self.activities.stop,self.handles).stopped)
        self.activities.monitor.stop.assert_called_once_with(self.handles)

    def test_foreign_workflow_cannot_poll_or_stop(self):
        foreign=replace(self.handles,workflow_id=workflow_id('job-two'))
        for method in [self.activities.poll,self.activities.stop]:
            with self.assertRaises(ApplicationError):self.env.run(method,foreign)
        self.activities.monitor.poll.assert_not_called();self.activities.monitor.stop.assert_not_called()

    def test_only_transient_monitor_errors_can_retry(self):
        from orchestration.monitor import MonitorBlocked,MonitorUnavailable
        for error,non_retryable in [(MonitorBlocked('Scope changed'),True),(MonitorUnavailable('private-value'),False)]:
            self.activities.monitor.poll.side_effect=error
            with self.subTest(error=type(error).__name__),self.assertRaises(ApplicationError) as caught:
                self.env.run(self.activities.poll,self.handles)
            self.assertEqual(caught.exception.non_retryable,non_retryable)
            self.assertNotIn('private-value',str(caught.exception))
