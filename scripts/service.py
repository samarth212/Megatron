#!/usr/bin/env python3
"""Manage one local Temporal worker LaunchAgent for all jobs."""
import argparse
import os
from pathlib import Path
import plistlib
import subprocess

ROOT=Path(__file__).resolve().parents[1]
LAUNCH_AGENTS=Path.home()/'Library/LaunchAgents'
DOMAIN=f'gui/{os.getuid()}'


def service_identity():
    label='local.megatron.worker'
    return label,LAUNCH_AGENTS/(label+'.plist')


def service_definition():
    label,_=service_identity()
    env={'PATH':'/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'}
    if 'COLIMA_HOME' in os.environ:env['COLIMA_HOME']=os.environ['COLIMA_HOME']
    # Only local service routing may be inherited; never bake credentials in a plist.
    if 'MEGATRON_TEMPORAL_ADDRESS' in os.environ:
        from temporal_jobs import address
        env['MEGATRON_TEMPORAL_ADDRESS']=address()
    logs=ROOT/'.local/temporal'
    return {'Label':label,'ProgramArguments':[str(ROOT/'.local/temporal-venv/bin/python'),str(ROOT/'scripts/temporal_jobs.py'),'worker'],
        'WorkingDirectory':str(ROOT),'RunAtLoad':True,'KeepAlive':True,'ProcessType':'Background','ThrottleInterval':30,
        'EnvironmentVariables':env,'StandardOutPath':str(logs/'worker.stdout'),'StandardErrorPath':str(logs/'worker.stderr')}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['install','start','stop','status'])
    args=parser.parse_args();label,path=service_identity()
    if args.action=='install':
        if path.exists() and plistlib.loads(path.read_bytes()).get('WorkingDirectory')!=str(ROOT):
            raise SystemExit('Preserving an unrelated LaunchAgent with the same label')
        (ROOT/'.local/temporal').mkdir(parents=True,exist_ok=True)
        path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(plistlib.dumps(service_definition()));path.chmod(0o600)
        print('Installed '+str(path));return
    if args.action=='start':
        if not path.exists():raise SystemExit('Install the worker service first')
        if subprocess.run(['launchctl','print',DOMAIN+'/'+label],capture_output=True).returncode==0:
            print('Worker already loaded');return
        subprocess.run(['launchctl','bootstrap',DOMAIN,str(path)],check=True);print('Worker loaded');return
    if args.action=='stop':
        result=subprocess.run(['launchctl','bootout',DOMAIN+'/'+label],capture_output=True)
        print('Worker stopped' if result.returncode==0 else 'Worker not loaded');return
    result=subprocess.run(['launchctl','print',DOMAIN+'/'+label],capture_output=True,text=True)
    if result.returncode:print('Worker not loaded');return
    for line in result.stdout.splitlines():
        if any(term in line for term in ['state =','pid =','last exit code =']):print(line.strip())


if __name__=='__main__':main()
