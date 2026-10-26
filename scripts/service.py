#!/usr/bin/env python3
"""Manage this project's user LaunchAgent; no credentials in its plist."""
import argparse
import os
import pathlib
import plistlib
import subprocess
import sys

ROOT=pathlib.Path(__file__).resolve().parents[1]
LABEL='local.bug-bounty.supervisor'
DOMAIN=f'gui/{os.getuid()}'
PLIST=pathlib.Path.home()/'Library/LaunchAgents'/f'{LABEL}.plist'

def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['install','start','stop','status']);args=parser.parse_args()
    if args.action=='install':
        content={'Label':LABEL,'ProgramArguments':[sys.executable,str(ROOT/'scripts/supervise.py'),'run'],
            'WorkingDirectory':str(ROOT),'RunAtLoad':True,'KeepAlive':True,'ProcessType':'Background','ThrottleInterval':30,
            'EnvironmentVariables':{'PATH':'/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin',
                **({'COLIMA_HOME':os.environ['COLIMA_HOME']} if os.environ.get('COLIMA_HOME') else {})},
            'StandardOutPath':str(ROOT/'.local/supervisor/service.stdout'),'StandardErrorPath':str(ROOT/'.local/supervisor/service.stderr')}
        if PLIST.exists():
            prior=plistlib.loads(PLIST.read_bytes())
            if prior.get('WorkingDirectory')!=str(ROOT): raise SystemExit('Preserving an existing unrelated LaunchAgent with the same label')
        PLIST.parent.mkdir(parents=True,exist_ok=True)
        PLIST.write_bytes(plistlib.dumps(content));PLIST.chmod(0o600)
        print('Installed '+str(PLIST));return
    if args.action=='start':
        if not PLIST.exists(): raise SystemExit('Install first')
        existing=subprocess.run(['launchctl','print',DOMAIN+'/'+LABEL],capture_output=True)
        if existing.returncode==0: print('Service already loaded');return
        subprocess.run(['launchctl','bootstrap',DOMAIN,str(PLIST)],check=True);print('Service loaded');return
    if args.action=='stop':
        result=subprocess.run(['launchctl','bootout',DOMAIN+'/'+LABEL],capture_output=True,text=True)
        print('Service stopped' if result.returncode==0 else 'Service not loaded');return
    result=subprocess.run(['launchctl','print',DOMAIN+'/'+LABEL],capture_output=True,text=True)
    if result.returncode: print('Service not loaded');return
    for line in result.stdout.splitlines():
        if any(term in line for term in ['state =','pid =','last exit code =']): print(line.strip())

if __name__=='__main__': main()
