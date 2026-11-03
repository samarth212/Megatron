import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import configure
import jobs
import programs
from launch_policy import validate
from launch_gateway import arm
from launch_fixture import provision


class OwnerApprovalTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.program,self.profile=provision(self.root)
        self.program.update(platform='owner-project',authorization_mode='owner-approved',window=None)
        jobs.atomic_json(self.root/'programs/fixture/program.json',self.program)

    def test_owner_policy_has_no_calendar_expiry(self):
        settings=validate(self.root,'fixture')
        self.assertIsNone(settings['window_end'])
        program=settings['program']
        first=configure.build_roe(program,dt.datetime(2026,1,1,tzinfo=dt.timezone.utc))
        later=configure.build_roe(program,dt.datetime(2030,1,1,tzinfo=dt.timezone.utc))
        self.assertEqual(first,later)
        self.assertEqual(first['machine_enforcement']['authorized_windows'],[])
        self.assertEqual(first['authorization_mode'],'owner-approved')

    def test_external_program_cannot_use_owner_mode(self):
        self.program['platform']='external-program'
        jobs.atomic_json(self.root/'programs/fixture/program.json',self.program)
        with self.assertRaises((ValueError,TypeError)):
            validate(self.root,'fixture')

    def test_job_deadline_is_still_bounded_without_a_calendar_window(self):
        job=jobs.create(self.root,'fixture','owner-job')
        (job.directory/'gateway').mkdir()
        before=dt.datetime.now(dt.timezone.utc).timestamp()
        deadline=arm(job,2700,None)
        self.assertGreaterEqual(deadline,before+2700)
        self.assertLess(deadline,before+2702)
        with self.assertRaises(FileExistsError):arm(job,2700,None)
