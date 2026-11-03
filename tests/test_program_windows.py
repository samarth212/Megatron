import datetime as dt
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import configure
import programs
from launch_fixture import provision


class ProgramWindowTests(unittest.TestCase):
    def test_new_york_day_remains_valid_after_utc_midnight(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);provision(root)
            program=programs.load(root,'fixture')
            program['window']={'start':'2026-11-02','end':'2026-11-02','timezone':'America/New_York'}
            start,end=programs.window_bounds(program)
            evening=dt.datetime(2026,11,3,1,15,tzinfo=dt.timezone.utc)
            self.assertTrue(start <= evening < end)
            self.assertEqual(end.astimezone(dt.timezone.utc),dt.datetime(2026,11,3,5,tzinfo=dt.timezone.utc))
            roe=configure.build_roe(program,evening)
            self.assertEqual(roe['machine_enforcement']['authorized_windows'][0][1],end.isoformat())
            self.assertFalse(start <= end < end)

    def test_programs_without_timezone_keep_utc_semantics(self):
        start,end=programs.window_bounds({'window':{'start':'2026-11-02','end':'2026-11-02'}})
        self.assertEqual(start.utcoffset(),dt.timedelta(0))
        self.assertEqual(end,dt.datetime(2026,11,3,tzinfo=dt.timezone.utc))
