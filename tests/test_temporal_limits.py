"""CLI limits are validated without contacting Temporal or changing a job."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import temporal_jobs


class TemporalLimitTests(unittest.TestCase):
    def test_defaults_remain_unchanged(self):
        self.assertEqual(temporal_jobs.monitoring_limits(SimpleNamespace()),(15,900,7200))

    def test_explicit_25_minute_start(self):
        with patch.object(sys,'argv',['temporal_jobs','start','--job','fixture-job',
                '--max-seconds','1500','--stall-seconds','240','--poll-seconds','10']):
            args=temporal_jobs.arguments()
        self.assertEqual(temporal_jobs.monitoring_limits(args),(10,240,1500))

    def test_invalid_limits_fail_before_submission(self):
        for args in [SimpleNamespace(max_seconds=1),SimpleNamespace(poll_seconds=0),
                     SimpleNamespace(max_seconds=86401),SimpleNamespace(stall_seconds=8000)]:
            with self.subTest(args=args),self.assertRaises(ValueError):temporal_jobs.monitoring_limits(args)
