import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import sys
import shutil
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import configure
import jobs
import preflight

SOURCE = Path(__file__).resolve().parents[1]


class DeploymentIsolationTests(unittest.TestCase):
    def setUp(self):
        source_check = patch.object(preflight, 'verify_runtime', return_value={'revision':'fixture'})
        source_check.start()
        self.addCleanup(source_check.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ['lab/scope.md']:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((SOURCE / name).read_bytes())
        jobs.atomic_json(self.root / '.local/secrets/provider.json', {
            'base_url':'https://provider.invalid/v1','api_key':'test-only','model':'fixture',
        })
        with patch.object(configure, 'ROOT', self.root), patch.object(configure, 'LOCAL', self.root / '.local'), patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(io.StringIO()):
            self.a = configure.configure(job_id='job-one')
            self.b = configure.configure(job_id='job-two')

    def inspect(self, job, service, workspace=None):
        workspace = workspace or job.workspace
        nets = [job.project + ('_labnet' if service == 'sandbox' else '_control')]
        return json.dumps([{'State':{'Running':True}, 'NetworkSettings':{'Networks':dict.fromkeys(nets)},
            'HostConfig':{'PortBindings':{}}, 'Config':{'Env':[]},
            'Mounts':[{'Destination':'/workspace','Source':str(workspace),'RW':True},
                      {'Destination':'/workspace/plan','Source':str(workspace/'plan'),'RW':True},
                      {'Destination':'/workspace/.red-approved','Source':str(workspace/'.red-approved'),'RW':False}, {'Destination':'/adapter','Source':str(preflight.ROOT/'adapter'),'RW':False}]}])

    def test_docker_inspection_helper_needs_no_job_or_stack_secrets(self):
        with patch.object(preflight.subprocess, 'check_output', return_value='[]') as inspect, patch.object(jobs, 'deployment_environment', side_effect=AssertionError('inspection must not load stack secrets')):
            self.assertEqual(preflight.docker('network', 'inspect', self.a.project + '_labnet'), '[]')
        inspect.assert_called_once_with([preflight.DOCKER, 'network', 'inspect', self.a.project + '_labnet'], text=True, cwd=preflight.ROOT)

    def test_docker_desktop_mount_aliases_still_require_the_same_job(self):
        alias = '/host_mnt' + str(self.a.workspace.resolve())
        foreign = '/host_mnt' + str(self.b.workspace.resolve())
        with patch.object(preflight.sys, 'platform', 'darwin'):
            self.assertTrue(preflight.mount_source_matches(alias, self.a.workspace))
            self.assertTrue(preflight.mount_source_matches(str(self.a.workspace), self.a.workspace))
            self.assertFalse(preflight.mount_source_matches(foreign, self.a.workspace))
        with patch.object(preflight.sys, 'platform', 'linux'):
            self.assertFalse(preflight.mount_source_matches(alias, self.a.workspace))

    def test_preflight_checks_only_the_explicit_job(self):
        def docker(*args):
            if args[0] == 'network':
                self.assertEqual(args[-1], self.a.project + '_labnet')
                return '[{"Internal":true}]'
            service = args[-1].removeprefix(self.a.project + '-').removesuffix('-1')
            self.assertIn(service, ['sandbox','langgraph','litellm'])
            return self.inspect(self.a, service)
        result = types.SimpleNamespace(stdout='{"applied":true,"enforce":true}\n', returncode=0)
        with patch.object(preflight, 'docker', side_effect=docker), patch.object(preflight.subprocess, 'run', return_value=result) as commands:
            checks = preflight.check(self.a)
        self.assertEqual(checks['job_id'], self.a.id)
        self.assertTrue((self.a.evidence/'preflight.json').exists())
        self.assertFalse((self.b.evidence/'preflight.json').exists())
        for call in commands.call_args_list:
            self.assertIn(str(self.a.stack_env), call.args[0])
            self.assertEqual(call.kwargs['env']['BB_JOB_ID'], self.a.id)

    def test_preflight_rejects_another_jobs_workspace(self):
        def docker(*args):
            if args[0] == 'network': return '[{"Internal":true}]'
            return self.inspect(self.a, 'sandbox', workspace=self.b.workspace)
        with patch.object(preflight, 'docker', side_effect=docker), patch.object(preflight.subprocess, 'run') as commands:
            with self.assertRaisesRegex(AssertionError, 'this job workspace'):
                preflight.check(self.a)
        commands.assert_not_called()

    def test_ambient_job_environment_cannot_redirect_the_stack(self):
        with patch.dict(os.environ, {'BB_JOB_ID':self.b.id,'BB_WORKSPACE':str(self.b.workspace),'NEO4J_PASSWORD':'foreign'}):
            env = jobs.deployment_environment(self.a)
        self.assertEqual(env['BB_WORKSPACE'], str(self.a.workspace))
        self.assertEqual(env['BB_JOB_ID'], self.a.id)
        self.assertNotEqual(env['NEO4J_PASSWORD'], 'foreign')
        self.assertNotEqual(jobs.compose(self.a), jobs.compose(self.b))

    def test_changed_compiled_job_paths_are_rejected(self):
        text = self.a.stack_env.read_text().replace(str(self.a.workspace), str(self.b.workspace))
        self.a.stack_env.write_text(text)
        with self.assertRaisesRegex(ValueError, 'BB_WORKSPACE'):
            jobs.deployment_environment(self.a)

    def test_two_compose_projects_render_distinct_mounts_ports_and_volumes(self):
        docker = shutil.which('docker')
        if not docker:
            self.skipTest('docker compose CLI unavailable')
        version = subprocess.run([docker, 'compose', 'version'], capture_output=True, text=True)
        if version.returncode:
            self.skipTest('docker compose CLI unavailable')
        (self.root / 'compose.yaml').write_bytes((SOURCE / 'compose.yaml').read_bytes())
        configs = []
        for job in [self.a, self.b]:
            result = subprocess.run(jobs.compose(job, docker) + ['config', '--format', 'json'],
                env=jobs.deployment_environment(job), capture_output=True, text=True, cwd=self.root)
            self.assertEqual(result.returncode, 0, result.stderr)
            config = json.loads(result.stdout)
            self.assertEqual(config['name'], job.project)
            self.assertNotIn('mcp',config['services'])
            self.assertNotIn('artifacts',config['services'])
            adapter=next(v for v in config['services']['langgraph']['volumes'] if v['target']=='/adapter')
            self.assertTrue(adapter['read_only'])
            self.assertEqual(config['services']['langgraph']['environment']['DECEPTICON_ENGAGEMENT'],job.id)
            for service in ['sandbox', 'langgraph']:
                workspace = next(v for v in config['services'][service]['volumes'] if v['target'] == '/workspace')
                self.assertEqual(Path(workspace['source']).resolve(), job.workspace.resolve())
            for service, key in [('langgraph','api')]:
                port = config['services'][service]['ports'][0]
                self.assertEqual(int(port['published']), job.ports[key])
                self.assertEqual(port['host_ip'], '127.0.0.1')
            credentials = json.loads(config['services']['langgraph']['environment']['BB_CREDENTIALS'])
            self.assertEqual(credentials['alice'], 'alice-lab-only')
            configs.append(config)
        volume_names = [{v['name'] for v in c['volumes'].values()} for c in configs]
        self.assertFalse(volume_names[0] & volume_names[1])


if __name__ == '__main__':
    unittest.main()
