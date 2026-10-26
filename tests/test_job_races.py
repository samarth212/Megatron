"""Cross-process isolation checks. No containers, model calls, or targets."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
WORKER = r'''
import json,sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import jobs
root=Path(sys.argv[2]);action=sys.argv[3]
if action=='create':
    for i in range(4):jobs.create(root,'local-lab',sys.argv[4]+'-'+str(i))
elif action=='lock':
    job=jobs.load(root,sys.argv[4])
    try:
        with jobs.lock(job,'controller',blocking=False):
            if len(sys.argv)>5:
                Path(sys.argv[5]).write_text('ready')
                time.sleep(30)
    except BlockingIOError:sys.exit(9)
elif action=='publish':
    from completion import saved_completion
    job=jobs.load(root,sys.argv[4])
    for i in range(30):
        jobs.activate(job)
        jobs.atomic_json(job.supervisor/'state.json',{'job_id':job.id,'phase':'monitoring','thread_id':job.id+'-thread','run_id':job.id+'-run','revision':i})
    (job.workspace/'findings').mkdir(parents=True)
    (job.workspace/'report').mkdir()
    (job.workspace/'findings/fixture.md').write_text('test_fixture: true\nverification_status: verified\n')
    (job.workspace/'report/fixture.md').write_text('Synthetic routing fixture for '+job.id)
    result=saved_completion(root,job.workspace)
    assert result and all('/'+job.id+'/' in p for values in result.values() for p in values)
    jobs.atomic_json(job.directory/'routing-result.json',result)
'''


class JobRaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='megatron-races-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        sys.path.insert(0, str(SCRIPTS))
        import jobs
        self.jobs = jobs
        self.processes = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

    def worker(self, action, *args):
        env = os.environ.copy()
        env.pop('BB_JOB_ID', None)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        process = subprocess.Popen([sys.executable,'-c',WORKER,str(SCRIPTS),str(self.root),action,*args],
                                   env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        self.processes.append(process)
        return process

    def finish(self, process):
        _, error = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0, error)

    def test_parallel_job_creation_allocates_unique_ports_and_directories(self):
        processes = [self.worker('create', 'worker-'+str(i)) for i in range(8)]
        for process in processes:
            self.finish(process)
        jobs = [self.jobs.load(self.root,p.parent.name) for p in (self.root/'.local/jobs').glob('*/job.json')]
        self.assertEqual(len(jobs), 32)
        self.assertEqual(len({j.slot for j in jobs}), 32)
        self.assertEqual(len({j.workspace for j in jobs}), 32)
        ports = [port for job in jobs for port in job.ports.values()]
        self.assertEqual(len(ports), len(set(ports)))

    def test_second_controller_is_blocked_and_crash_releases_its_lock(self):
        a=self.jobs.create(self.root,'local-lab','job-one')
        b=self.jobs.create(self.root,'local-lab','job-two')
        ready=self.root/'ready'
        owner=self.worker('lock',a.id,str(ready))
        deadline=time.monotonic()+5
        while not ready.exists() and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertTrue(ready.exists())
        contender=self.worker('lock',a.id)
        contender.communicate(timeout=5)
        self.assertEqual(contender.returncode,9)
        self.finish(self.worker('lock',b.id))
        owner.kill();owner.communicate(timeout=5)
        self.finish(self.worker('lock',a.id))

    def test_parallel_state_and_result_writes_stay_with_their_job(self):
        a=self.jobs.create(self.root,'local-lab','job-one')
        b=self.jobs.create(self.root,'local-lab','job-two')
        processes=[self.worker('publish',job.id) for job in [a,b]]
        for process in processes:
            self.finish(process)
        self.assertIn(self.jobs.selected(self.root).id,[a.id,b.id])
        for job in [a,b]:
            state=json.loads((job.supervisor/'state.json').read_text())
            self.assertEqual(state['job_id'],job.id)
            self.assertEqual(state['thread_id'],job.id+'-thread')
            self.assertEqual(state['run_id'],job.id+'-run')
            self.assertEqual(state['revision'],29)
            result=json.loads((job.directory/'routing-result.json').read_text())
            self.assertTrue(all('/'+job.id+'/' in p for values in result.values() for p in values))


if __name__ == '__main__':
    unittest.main()
