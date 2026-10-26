#!/usr/bin/env python3
"""Manage a separate user LaunchAgent for each investigation job."""
import argparse
import os
from pathlib import Path
import plistlib
import subprocess
import sys

import jobs

ROOT = Path(__file__).resolve().parents[1]
LAUNCH_AGENTS = Path.home() / 'Library/LaunchAgents'
DOMAIN = f'gui/{os.getuid()}'


def service_identity(job):
    label = 'local.megatron.supervisor.' + job.id if job.id else 'local.bug-bounty.supervisor'
    return label, LAUNCH_AGENTS / (label + '.plist')


def service_definition(job):
    label, _ = service_identity(job)
    args = [sys.executable, str(ROOT / 'scripts/supervise.py'), 'run']
    if job.id:
        args += ['--job', job.id]
    env = {'PATH':'/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'}
    if 'COLIMA_HOME' in os.environ:
        env['COLIMA_HOME'] = os.environ['COLIMA_HOME']
    if job.id:
        env['BB_JOB_ID'] = job.id
    return {'Label':label, 'ProgramArguments':args, 'WorkingDirectory':str(ROOT),
            'RunAtLoad':True, 'KeepAlive':True, 'ProcessType':'Background', 'ThrottleInterval':30,
            'EnvironmentVariables':env, 'StandardOutPath':str(job.supervisor / 'service.stdout'),
            'StandardErrorPath':str(job.supervisor / 'service.stderr')}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['install','start','stop','status'])
    parser.add_argument('--job')
    args = parser.parse_args()
    job = jobs.selected(ROOT, args.job)
    label, path = service_identity(job)
    if args.action == 'install':
        content = service_definition(job)
        if path.exists():
            prior = plistlib.loads(path.read_bytes())
            if prior.get('WorkingDirectory') != str(ROOT):
                raise SystemExit('Preserving an existing unrelated LaunchAgent with the same label')
        job.supervisor.mkdir(parents=True, exist_ok=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(plistlib.dumps(content))
        path.chmod(0o600)
        print('Installed ' + str(path))
        return
    if args.action == 'start':
        if not path.exists():
            raise SystemExit('Install first')
        if subprocess.run(['launchctl','print',DOMAIN + '/' + label],capture_output=True).returncode == 0:
            print('Service already loaded')
            return
        subprocess.run(['launchctl','bootstrap',DOMAIN,str(path)],check=True)
        print('Service loaded')
        return
    if args.action == 'stop':
        result = subprocess.run(['launchctl','bootout',DOMAIN + '/' + label],capture_output=True,text=True)
        print('Service stopped' if result.returncode == 0 else 'Service not loaded')
        return
    result = subprocess.run(['launchctl','print',DOMAIN + '/' + label],capture_output=True,text=True)
    if result.returncode:
        print('Service not loaded')
        return
    for line in result.stdout.splitlines():
        if any(term in line for term in ['state =','pid =','last exit code =']):
            print(line.strip())


if __name__ == '__main__':
    main()
