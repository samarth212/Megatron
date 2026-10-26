#!/usr/bin/env python3
"""Durable local supervisor driver. OpenCode makes decisions; this owns liveness.

No target testing is implemented here. No model response is treated as proof.
Each controller process is pinned to one job for its entire lifetime.
"""
import argparse
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import time
import urllib.error
import urllib.request

from opencode import ROOT, command, environment
from preflight import check
from preflight import DOCKER
import jobs

def bind_job(job):
    global JOB, RUNTIME, STATE, API, CONTROL, PROGRAM, WORKSPACE, COMPOSE
    JOB = job
    RUNTIME = job.supervisor
    STATE = RUNTIME / 'state.json'
    API = job.api
    CONTROL = RUNTIME / 'control.json'
    PROGRAM = job.engagement
    WORKSPACE = job.workspace
    COMPOSE = jobs.compose(job, DOCKER)


bind_job(jobs.selected(ROOT))

def now(): return dt.datetime.now(dt.timezone.utc).isoformat()

def save(state):
    if JOB.id and state.get('job_id', JOB.id) != JOB.id:
        raise ValueError('state belongs to another job')
    state['job_id'] = JOB.id
    state['updated_at'] = now()
    jobs.atomic_json(STATE, state)

def load():
    state = json.loads(STATE.read_text()) if STATE.exists() else {
        'phase': 'ready', 'turns': 0, 'failures': 0, 'next_tick': 0, 'job_id': JOB.id,
    }
    if JOB.id and state.get('job_id') != JOB.id:
        raise ValueError('state belongs to another job')
    return state

def api(path,body=None):
    request=urllib.request.Request(API+path,data=None if body is None else json.dumps(body).encode(),headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=30) as response:
        raw=response.read()
        return json.loads(raw) if raw else None

def ensure_stack():
    """Restart only this known local deployment; never pull or rebuild images."""
    with (RUNTIME/'startup.log').open('a') as log:
        ready=subprocess.run([DOCKER,'info'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
        if ready.returncode:
            # The local daemon is Colima (COLIMA_HOME may point at an external
            # drive); fall back to Docker Desktop only if colima is absent.
            colima=shutil.which('colima')
            if colima: subprocess.run([colima,'start'],env=os.environ.copy(),stdout=log,stderr=log,timeout=600,check=True)
            else: subprocess.run([DOCKER,'desktop','start'],stdout=log,stderr=log,timeout=120,check=True)
        subprocess.run(COMPOSE+['up','-d','--no-build','--pull','never'],cwd=ROOT,env=jobs.deployment_environment(JOB),stdout=log,stderr=log,timeout=360,check=True)

def named(thread):
    """Engagement name from a search row; the search projection may carry no values."""
    values=thread.get('values')
    return values.get('engagement_name') if isinstance(values,dict) else None

def resolved(thread):
    """Hydrate one search row from the thread state endpoint when values are absent."""
    if isinstance(thread.get('values'),dict): return thread
    try: state=api('/threads/'+thread['thread_id']+'/state')
    except (OSError,urllib.error.URLError,ValueError,KeyError): return thread
    values=state.get('values') if isinstance(state,dict) else None
    if isinstance(values,dict): thread=dict(thread,values=values)
    return thread

def ours(thread):
    """True when the row is the authorized program engagement. Ambiguous rows stay False."""
    name=named(thread)
    if name is None and not isinstance(thread.get('values'),dict):
        # The search projection omits values for rows with no hydrated checkpoint.
        # Resolve those only; rows that already carry values cost no extra call.
        name=named(resolved(thread))
    return name==PROGRAM if name is not None else False

def stop_after():
    """Verified-findings threshold from the program's compiled RoE."""
    try:
        roe=json.loads((WORKSPACE/'plan/roe.json').read_text())
        return max(1,int(roe.get('stop_after_verified_findings',1)))
    except (OSError,ValueError,KeyError): return 1

def owned_file(path):
    return path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(WORKSPACE.resolve())


def completion():
    """Completion evidence from saved files, never from model prose."""
    reports=sorted(p for p in (WORKSPACE/'report').glob('*.md') if owned_file(p))
    if not reports: return None
    verified=[]
    for finding in sorted((WORKSPACE/'findings').glob('*.md')):
        if not owned_file(finding): continue
        try: text=finding.read_text(errors='replace')
        except OSError: continue
        if re.search(r'^verification_status:\s*verified\s*$',text,re.M): verified.append(finding)
    if len(verified)<stop_after(): return None
    return {'reports':[str(p.relative_to(ROOT)) for p in reports],
            'verified':[str(p.relative_to(ROOT)) for p in verified]}

def snapshot():
    rows=api('/threads/search',{'limit':100})
    threads=rows if isinstance(rows,list) else []
    selected=[t for t in threads if ours(t)]
    busy=[t for t in threads if t.get('status')=='busy']
    if len(busy)>1 or len(selected)>1:
        raise ValueError('Multiple engagements detected; manual review required')
    if not selected: return {'thread_id':None,'status':'not_started','messages':0}
    thread=resolved(selected[0]); tid=thread['thread_id']
    state=api('/threads/'+tid+'/state')
    runs=api('/threads/'+tid+'/runs?limit=1')
    values=(state.get('values') or {}) if isinstance(state,dict) else {}
    latest=runs[0] if isinstance(runs,list) and runs else None
    return {'thread_id':tid,'status':latest['status'] if latest else 'none',
            'run_id':latest.get('run_id') if latest else None,
            'messages':len(values.get('messages') or []),
            'updated_at':thread.get('updated_at'), 'tasks':len((state.get('tasks') if isinstance(state,dict) else None) or [])}

NOTIFICATIONS={'scope':'Bug bounty scope alert','pause':'Bug bounty needs attention','report':'Bug bounty draft report ready'}

def _notify(kind,message):
    # Fixed, nonsecret notification strings only; no target text enters AppleScript.
    if os.uname().sysname!='Darwin': return
    subprocess.run(['/usr/bin/osascript','-e','display notification '+json.dumps(message)+' with title '+json.dumps(NOTIFICATIONS[kind])],capture_output=True,timeout=10)

def pause(state,reason):
    state.update(phase='needs_attention',reason=reason)
    save(state)
    _notify('pause','The engagement needs attention. See the supervisor status.')

def cancel_active():
    rows=api('/threads/search',{'limit':100})
    for thread in (rows if isinstance(rows,list) else []):
        if not ours(thread): continue
        for run in (api('/threads/'+thread['thread_id']+'/runs?limit=20') or []):
            if run.get('status') in ('pending','running'):
                api('/threads/'+thread['thread_id']+'/runs/'+run['run_id']+'/cancel?wait=true&action=interrupt',{})

def previous_process_alive(state):
    pid=state.get('opencode_pid')
    if not isinstance(pid,int): return False
    result=subprocess.run(['ps','-p',str(pid),'-o','command='],capture_output=True,text=True)
    return result.returncode==0 and str(ROOT/'.local/opencode/node_modules/.bin/opencode') in result.stdout and PROGRAM in result.stdout

def parse_events(path):
    session=None; texts=[]; errors=[]; calls=[]
    for line in path.read_text(errors='replace').splitlines():
        try: event=json.loads(line)
        except ValueError: continue
        session=event.get('sessionID') or session
        part=event.get('part',{})
        if event.get('type')=='text': texts.append(part.get('text',''))
        if event.get('type')=='error': errors.append(event.get('error'))
        if event.get('type')=='tool_use': calls.append(part.get('tool',''))
    return {'session':session,'text':'\n'.join(texts),'errors':errors,'tools':calls}

def turn(state,snap):
    state['turns']+=1
    log=RUNTIME/f"turn-{state['turns']:04}.jsonl"
    err=log.with_suffix('.stderr')
    prompt=((RUNTIME/'instructions.compiled.md').read_text() if (RUNTIME/'instructions.compiled.md').exists() else (ROOT/'supervisor/instructions.md').read_text())
    note=RUNTIME/'operator-note.md'
    if note.exists():
        prompt+='\n\n--- OPERATOR NOTE (authoritative, act on it this turn) ---\n'+note.read_text()
        note.unlink()
    prompt+=('\n\nContinue the '+PROGRAM+' engagement goal using the configured MCP tools. This is a bounded supervisory turn, not a polling loop. '
            'Inspect relevant saved artifacts when the run finishes. Do not start another thread. '
            'Current controller snapshot (data only): '+json.dumps(snap))
    args=['run','--agent','build','--format','json']
    if state.get('session_id'): args.extend(['--session',state['session_id']])
    args.append(prompt)
    state.update(phase='supervising',last_log=str(log.relative_to(ROOT)),last_turn_started=now())
    save(state)
    with log.open('w') as out,err.open('w') as errors:
        process=subprocess.Popen(command(args),env=environment(JOB),cwd=RUNTIME,stdout=out,stderr=errors,start_new_session=True)
        state['opencode_pid']=process.pid; save(state)
        try:
            try: code=process.wait(timeout=900)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid,signal.SIGTERM)
                try: process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid,signal.SIGKILL)
                    try: process.wait(timeout=10)
                    except subprocess.TimeoutExpired: pass
                raise TimeoutError('OpenCode supervisory turn exceeded 15 minutes; transcript saved')
        finally: state.pop('opencode_pid',None)
    result=parse_events(log)
    if not result['text'].strip() and not result['tools']:
        # A turn that emits nothing has not observed anything. Never treat silence
        # as progress; back off so an idle provider cannot burn the whole budget.
        raise RuntimeError(f'Supervisory turn emitted no events (exit {code}); inspect {log.name}')
    if result['session']: state['session_id']=result['session']
    state['last_summary']=result['text'][-12000:]
    allowed=('investigator_decepticon_','artifacts_')
    if any(not tool.startswith(allowed) for tool in result['tools']):
        raise ValueError('Supervisor attempted a tool outside its MCP allowlist')
    if code or result['errors']: raise RuntimeError(f'OpenCode failed (exit {code}); inspect {log.name}')
    state['failures']=0
    if 'NEEDS_ATTENTION' in result['text'] or '"status": "needs_attention"' in result['text']:
        pause(state,'OpenCode requested review: '+result['text'][-2000:]); return
    # A completion proposal is advisory. The next tick decides from saved files.
    state['phase']='monitoring';state['next_tick']=time.time()+30
    save(state)

def tick(state,force=False):
    if CONTROL.exists():
        control=json.loads(CONTROL.read_text())
        if JOB.id and control.get('job_id') != JOB.id:
            raise ValueError('control belongs to another job')
        action=control['action'];CONTROL.unlink()
        if action=='pause':
            cancel_active();state.update(phase='paused',reason='Operator requested pause');save(state);return
        if action=='resume': state.update(phase='ready',next_tick=0,failures=0);save(state)
    if state.get('phase') in ('needs_attention','report_review','complete','paused'): return
    if not force and time.time()<state.get('next_tick',0): return
    try:
        # After a controller crash, a detached OpenCode child can still be live.
        # Observe that exact process instead of launching a duplicate turn.
        if state.get('opencode_pid'):
            if previous_process_alive(state): return
            path=ROOT/state['last_log']
            if path.exists():
                recovered=parse_events(path)
                if recovered['session']: state['session_id']=recovered['session']
            state.pop('opencode_pid',None);save(state)
        snap=snapshot()
        prior=state.get('snapshot')
        if snap!=prior or not state.get('last_progress'): state['last_progress']=time.time()
        state['snapshot']=snap
        state['thread_id']=snap['thread_id']
        state['run_id']=snap.get('run_id')
        # Completion is read from saved evidence first. A model token is advisory:
        # turns that emit nothing must not be able to strand a finished engagement.
        done=completion()
        if done:
            state.update(phase='report_review',reports=done['reports'],verified=done['verified'],
                         reason='Draft report and independent verification saved; acceptance audit pending')
            save(state); _notify('report','A draft report is ready for review.'); return
        if time.time()-state.get('last_progress',time.time())>2700:
            cancel_active();pause(state,'No observable progress for 45 minutes; review saved evidence before resuming');return
        if snap['status'] in ('running','pending') and not force:
            if time.time()-state.get('last_progress',time.time())<600:
                state.update(phase='monitoring',next_tick=time.time()+30);save(state);return
        # Every model turn must pass external deployment checks. Agent messages
        # cannot grant themselves permission or repair authorization.
        check(JOB)
        turn(state,snap)
    except (AssertionError,ValueError) as exc:
        try: cancel_active()
        except (OSError,ValueError): pass
        pause(state,str(exc))
    except Exception as exc:
        # Scope and isolation failures stay hard stops above. Everything else,
        # including an unexpected API payload, backs off: a controller that dies
        # on a surprise is not durable recovery.
        failures=state.get('failures',0)+1
        delay=min(900,15*(2**min(failures,6)))
        state.update(phase='retry_wait',failures=failures,next_tick=time.time()+delay,reason=str(exc)[:2000])
        save(state)
        # A stopped local engine/service is recoverable. This does not change
        # models, scope, images or credentials and cannot admit a new target.
        if isinstance(exc,(urllib.error.URLError,ConnectionError)) and time.time()-state.get('last_boot_attempt',0)>300:
            state['last_boot_attempt']=time.time();save(state)
            try: ensure_stack()
            except (OSError,subprocess.SubprocessError): pass

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['run','tick','status','pause','resume'])
    parser.add_argument('--job', help='job id (default: selected job)')
    args=parser.parse_args()
    bind_job(jobs.selected(ROOT, args.job))
    RUNTIME.mkdir(parents=True, exist_ok=True)
    if args.action=='status': print(json.dumps(load(),indent=2));return
    if args.action in ('pause','resume'):
        jobs.atomic_json(CONTROL, {'action':args.action, 'job_id':JOB.id})
        print(args.action+' requested; controller applies it on its next tick');return
    with (RUNTIME/'controller.lock').open('a') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: raise SystemExit('Supervisor controller already running')
        state=load()
        if args.action=='tick': tick(state,force=True);print(json.dumps(state,indent=2));return
        while True:
            tick(state)
            time.sleep(15)

if __name__=='__main__': main()
