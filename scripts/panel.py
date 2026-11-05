#!/usr/bin/env python3
"""Local control panel for the bug-bounty rig, reachable over Tailscale.

A single stdlib HTTP server that shows live status and runs the *existing*
make targets. It adds no new capability: every action maps to a Makefile
target or a Temporal worker command the operator already runs by hand,
so the scope/approval gates (configure clears approval; approve writes the
exact-byte digest; preflight fails closed) are untouched. The model never
reaches this; it is an operator console.

Binds to the Tailscale IPv4 by default so it is reachable only from the
tailnet, and requires a per-install token. It never reads or returns the
secret file contents to the browser.
"""
import argparse
import datetime as dt
import hashlib
import http.cookies
import json
import os
import pathlib
import secrets as secretslib
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import programs  # noqa: E402
import jobs
from completion import verified_marker

ROOT = pathlib.Path(__file__).resolve().parents[1]
LOCAL = ROOT / '.local'
JOBS = LOCAL / 'panel' / 'jobs'
TOKEN_FILE = LOCAL / 'secrets' / 'panel.token'
DOCKER = shutil.which('docker') or '/usr/local/bin/docker'

# Long-running targets run as a background job whose output is tailed in the UI.
# Fast controls run inline. Nothing here accepts a free-form command.
MAKE_ACTIONS = {'configure','build','pull','up','preflight','provider_check','approve','start','stack_stop','new_job'}
MAKE_TARGET = {'provider_check':'provider-check','new_job':'configure','start':'run','stack_stop':'stack-stop'}
FAST_ACTIONS = {
    'stop': ['temporal_jobs.py','stop'],
    'service_install': ['service.py','install'],
    'service_start': ['service.py','start'],
}

JOB_LOCK = threading.Lock()
CURRENT_JOB = None  # {'action','program','log','pid','started','status','returncode'}


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def load_token():
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    if TOKEN_FILE.is_file():
        tok = TOKEN_FILE.read_text().strip()
        if tok:
            return tok
    tok = secretslib.token_urlsafe(24)
    TOKEN_FILE.write_text(tok + '\n')
    TOKEN_FILE.chmod(0o600)
    return tok


def active_program():
    return jobs.selected(ROOT).program


def list_jobs():
    directory = LOCAL / 'jobs'
    if not directory.is_dir():
        return []
    return [{'id':job.id, 'program':job.program} for job in
            (jobs.load(ROOT, path.name) for path in sorted(directory.iterdir())
             if path.is_dir() and not path.is_symlink() and (path / 'job.json').is_file())]


def profile_for(name):
    return 'lab' if name == 'local-lab' else 'live'


def list_programs():
    names = ['local-lab']
    directory = ROOT / 'programs'
    if directory.is_dir():
        for child in sorted(directory.iterdir()):
            if child.is_dir() and programs.NAME_RE.fullmatch(child.name) and (child / 'program.json').is_file():
                names.append(child.name)
    return names


def temporal_python():
    return str(ROOT/'.local/temporal-venv/bin/python')


def workflow_state(job):
    if not job.id: return {'phase':'not_configured','reason':'Create a named job first'}
    try:
        out=subprocess.run([temporal_python(),'scripts/temporal_jobs.py','status','--job',job.id],
            cwd=ROOT,capture_output=True,text=True,timeout=12)
        if out.returncode: raise ValueError('status unavailable')
        state=json.loads(out.stdout)
        if state.get('job_id')!=job.id:raise ValueError('foreign status')
        return state
    except (OSError,ValueError,subprocess.SubprocessError):
        return {'phase':'unavailable','reason':'Check the local Temporal service and worker setup'}


def compose_ps(job=None):
    job = job or jobs.selected(ROOT)
    if not job.stack_env.exists():
        return {'services':[], 'error':'Configure this job first'}
    out = subprocess.run(jobs.compose(job, DOCKER) + ['ps', '--format', 'json'],
                         cwd=ROOT, env=jobs.deployment_environment(job), capture_output=True, text=True, timeout=20)
    if out.returncode != 0:
        return {'error': (out.stderr or out.stdout or 'docker compose ps failed').strip()[:400]}
    rows = []
    text = out.stdout.strip()
    if not text:
        return {'services': []}
    try:
        parsed = json.loads(text)
        rows = parsed if isinstance(parsed, list) else [parsed]
    except ValueError:
        for line in text.splitlines():
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
    services = [{'name': r.get('Service') or r.get('Name'),
                 'state': r.get('State'),
                 'status': r.get('Status'),
                 'health': r.get('Health') or ''} for r in rows]
    services.sort(key=lambda s: s['name'] or '')
    return {'services': services}


def roe_summary(job=None):
    """Non-secret scope summary + exact-byte approval status. No credentials."""
    job = job or jobs.selected(ROOT)
    roe_path = job.workspace / 'plan' / 'roe.json'
    if not roe_path.is_file():
        return {'present': False}
    try:
        roe = json.loads(roe_path.read_text())
    except (OSError, ValueError) as exc:
        return {'present': True, 'error': str(exc)[:200]}
    if roe.get('engagement_name') != job.engagement:
        return {'present':True, 'error':'RoE belongs to another job'}
    approved = False
    marker = job.workspace / '.red-approved'
    candidate = marker / 'approved' if marker.is_dir() else marker
    if candidate.is_file():
        want = 'roe:' + hashlib.sha256(roe_path.read_bytes()).hexdigest()
        approved = candidate.read_text().strip() == want
    return {
        'present': True,
        'engagement_name': roe.get('engagement_name'),
        'client': roe.get('client'),
        'engagement_type': roe.get('engagement_type'),
        'in_scope': [t.get('target') for t in roe.get('in_scope', []) if isinstance(t, dict)],
        'out_of_scope': [t.get('target') for t in roe.get('out_of_scope', []) if isinstance(t, dict)],
        'testing_window': roe.get('testing_window'),
        'stop_after': roe.get('stop_after_verified_findings'),
        'approved': approved,
    }


def evidence_counts(job=None):
    job = job or jobs.selected(ROOT)
    def owned(path):
        return path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(job.workspace.resolve())
    findings = sorted(p for p in (job.workspace / 'findings').glob('*.md') if owned(p))
    verified = 0
    for f in findings:
        try:
            if verified_marker(f.read_text(errors='replace')):
                verified += 1
        except OSError:
            pass
    reports = sorted(p for p in (job.workspace / 'report').glob('*.md') if owned(p))
    return {'findings': len(findings), 'verified': verified, 'reports': len(reports)}


def _lg(path, body=None, timeout=5, job=None):
    """Read-only call to the local LangGraph API (no auth, loopback only)."""
    job = job or jobs.selected(ROOT)
    req = urllib.request.Request(job.api + path,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None


def _message_view(m):
    """Collapse a LangGraph message dict to {role, name, text, tools}."""
    if not isinstance(m, dict):
        return None
    role = m.get('type') or m.get('role') or 'message'
    name = m.get('name') or ''
    content = m.get('content')
    if isinstance(content, list):
        chunks = []
        for c in content:
            if isinstance(c, dict):
                chunks.append(c.get('text') or c.get('content') or '')
            else:
                chunks.append(str(c))
        text = ' '.join(x for x in chunks if x)
    elif isinstance(content, str):
        text = content
    else:
        text = '' if content is None else json.dumps(content)[:600]
    tools = [t.get('name') for t in (m.get('tool_calls') or []) if isinstance(t, dict) and t.get('name')]
    if role == 'tool' and name:
        tools = tools or [name]
    return {'role': role, 'name': name, 'text': (text or '').strip()[:700], 'tools': tools}


def agent_activity(program, job=None):
    """Live Decepticon run + subagent progress from the LangGraph API. Read-only
    and defensive: if the stack is down or there's no thread yet, say so."""
    job = job or jobs.selected(ROOT)
    try:
        rows = _lg('/threads/search', {'limit': 100}, job=job)
    except Exception:
        return {'available': False}
    threads = rows if isinstance(rows, list) else []
    selected = None
    for t in threads:
        values = t.get('values')
        if not isinstance(values, dict):
            try:
                values = _lg('/threads/' + t['thread_id'] + '/state', job=job).get('values')
            except (OSError, ValueError, KeyError):
                continue
        if isinstance(values, dict) and values.get('engagement_name') == job.engagement:
            selected = t
            break
    if selected is None:
        return {'available': True, 'thread': None, 'threads': len(threads)}
    tid = selected.get('thread_id')
    try:
        state = _lg('/threads/' + tid + '/state', job=job)
        runs = _lg('/threads/' + tid + '/runs?limit=1', job=job)
    except Exception:
        return {'available': True, 'thread': tid, 'messages': 0, 'tasks': [], 'agents': [], 'recent': []}
    values = (state.get('values') or {}) if isinstance(state, dict) else {}
    messages = values.get('messages') or []
    tasks = (state.get('tasks') if isinstance(state, dict) else None) or []
    latest = runs[0] if isinstance(runs, list) and runs else None
    recent = [v for v in (_message_view(m) for m in messages[-8:]) if v]
    names = Counter(m.get('name') for m in messages if isinstance(m, dict) and m.get('name'))
    task_names = [t.get('name') if isinstance(t, dict) else str(t) for t in tasks]
    return {'available': True, 'thread': tid,
            'run_status': (latest.get('status') if isinstance(latest, dict) else None),
            'messages': len(messages), 'tasks': task_names,
            'agents': names.most_common(8), 'recent': recent,
            'updated_at': selected.get('updated_at')}


def worker_status():
    try:
        out=subprocess.run([sys.executable,'scripts/service.py','status'],
            cwd=ROOT,capture_output=True,text=True,timeout=5)
        text=(out.stdout+out.stderr).strip()
        return {'loaded':out.returncode==0 and 'not loaded' not in text.lower() and bool(text),'detail':text[:400]}
    except (OSError,subprocess.SubprocessError):
        return {'loaded':False,'detail':'Worker service status unavailable'}


def job_view():
    if CURRENT_JOB is None:
        return None
    j = dict(CURRENT_JOB)
    tail = ''
    try:
        tail = pathlib.Path(j['log']).read_text(errors='replace')[-6000:]
    except OSError:
        pass
    return {'action': j['action'], 'program': j['program'], 'job_id':j.get('job_id'), 'status': j['status'],
            'returncode': j.get('returncode'), 'started': j['started'], 'tail': tail}


def build_status(job=None):
    job = job or jobs.selected(ROOT)
    name = job.program
    state = workflow_state(job)
    return {
        'now': now(),
        'active_program': name,
        'active_job':job.id,
        'jobs':list_jobs(),
        'profile': profile_for(name),
        'programs': list_programs(),
        'workflow':state,
        'agent': agent_activity(name, job),
        'worker': worker_status(),
        'compose': compose_ps(job),
        'roe': roe_summary(job),
        'evidence': evidence_counts(job),
        'job': job_view(),
    }


def action_command(action, program, job):
    if action in MAKE_ACTIONS:
        command = ['make', MAKE_TARGET.get(action, action), f'PROGRAM={program}']
        if action == 'new_job':
            command.append('NEW=1')
        elif job.id:
            command.append(f'JOB={job.id}')
        return command
    script,operation=FAST_ACTIONS[action]
    if action=='stop': return [temporal_python(),'scripts/'+script,operation,'--job',job.id]
    return [sys.executable,'scripts/'+script,operation]


def _run_job(action, program, job):
    global CURRENT_JOB
    directory = JOBS / (job.id or 'legacy')
    directory.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    log = directory / f'{stamp}-{action}.log'
    command = action_command(action, program, job)
    env = os.environ.copy()
    env.pop('BB_JOB_ID', None)
    if job.id and action != 'new_job':
        env['BB_JOB_ID'] = job.id
    try:
        with log.open('w') as stream:
            stream.write(f'$ {" ".join(command)}\n# started {now()}\n\n')
            stream.flush()
            process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT)
            CURRENT_JOB.update(pid=process.pid, log=str(log))
            code = process.wait()
            stream.write(f'\n# exit {code} at {now()}\n')
        CURRENT_JOB.update(status='done', returncode=code)
    except OSError as error:
        log.write_text(str(error))
        CURRENT_JOB.update(status='done', returncode=1, log=str(log))


def start_action(action, program, job_id=None):
    global CURRENT_JOB
    if action not in MAKE_ACTIONS and action not in FAST_ACTIONS:
        return 400, {'error':f'unknown action: {action}'}
    if program not in list_programs():
        return 400, {'error':f'unknown program: {program}'}
    try:
        job = jobs.selected(ROOT, job_id)
    except (ValueError, OSError, KeyError) as error:
        return 400, {'error':str(error)}
    if action != 'new_job' and job.program != program:
        return 400, {'error':'Program does not match this job. Use New job to select another program.'}
    if action in {'start','stop'} and not job.id:
        return 400, {'error':'Create a named job first'}
    if action in FAST_ACTIONS:
        try:
            out=subprocess.run(action_command(action,program,job),cwd=ROOT,
                capture_output=True,text=True,timeout=12)
            if out.returncode:return 503, {'error':'Action failed; check the local Temporal service and worker setup'}
            return 200, {'action':action,'job_id':job.id,'output':out.stdout.strip()[:1000]}
        except (OSError,subprocess.SubprocessError):
            return 503, {'error':'Action failed; check the local Temporal service and worker setup'}
    with JOB_LOCK:
        if CURRENT_JOB is not None and CURRENT_JOB['status'] == 'running':
            return 409, {'error':f"a panel action is already running: {CURRENT_JOB['action']}"}
        CURRENT_JOB = {'action':action, 'program':program, 'job_id':job.id, 'status':'running',
                       'started':now(), 'log':'', 'pid':None, 'returncode':None}
    threading.Thread(target=_run_job, args=(action, program, job), daemon=True).start()
    return 200, {'started':action, 'program':program, 'job_id':job.id}


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bug-Bounty Rig</title>
<style>
:root{--bg:#0c0e12;--panel:#151922;--panel2:#1b2130;--line:#283042;--fg:#e7ecf3;--mut:#8b97ab;
--accent:#5b9dff;--ok:#38d39f;--warn:#f0b429;--bad:#ff6b6b;--mono:ui-monospace,SFMono-Regular,Menlo,monospace}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
header{display:flex;align-items:center;gap:16px;flex-wrap:wrap;padding:14px 18px;border-bottom:1px solid var(--line);
background:var(--panel);position:sticky;top:0;z-index:5}
h1{font-size:15px;margin:0;font-weight:600;letter-spacing:.2px}
.wrap{padding:16px;display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));max-width:1200px;margin:0 auto}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.card h2{font-size:12px;text-transform:uppercase;letter-spacing:.8px;color:var(--mut);margin:0 0 12px}
.badge{padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600;border:1px solid var(--line);white-space:nowrap}
.b-ok{color:var(--ok);border-color:#1f5c48;background:#0f241d}
.b-warn{color:var(--warn);border-color:#6b561a;background:#241f0f}
.b-bad{color:var(--bad);border-color:#6b2a2a;background:#240f0f}
.b-mut{color:var(--mut)}
.row{display:flex;justify-content:space-between;gap:12px;padding:5px 0;border-bottom:1px solid var(--panel2)}
.row:last-child{border-bottom:0}.k{color:var(--mut)}.v{text-align:right;font-weight:500}
.mono{font-family:var(--mono);font-size:12px}
button{font:inherit;font-weight:600;color:var(--fg);background:var(--panel2);border:1px solid var(--line);
border-radius:8px;padding:7px 12px;cursor:pointer}
button:hover{border-color:var(--accent)}button:disabled{opacity:.45;cursor:not-allowed}
button.danger:hover{border-color:var(--bad)}button.go:hover{border-color:var(--ok)}
.btns{display:flex;flex-wrap:wrap;gap:8px}
select{font:inherit;color:var(--fg);background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:6px 10px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{text-align:left;padding:5px 8px;border-bottom:1px solid var(--panel2)}
th{color:var(--mut);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.5px}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:7px;vertical-align:middle}
pre{background:#0a0c10;border:1px solid var(--line);border-radius:8px;padding:12px;overflow:auto;max-height:340px;
font-family:var(--mono);font-size:12px;white-space:pre-wrap;word-break:break-word;margin:0;color:#c6d0df}
.full{grid-column:1/-1}.tag{color:var(--mut);font-size:12px}.chip{display:inline-block;background:var(--panel2);
border:1px solid var(--line);border-radius:6px;padding:2px 8px;margin:2px 4px 2px 0;font-size:12px;font-family:var(--mono)}
#err{color:var(--bad);font-size:12px}.muted{color:var(--mut)}
.overlay{position:fixed;inset:0;background:rgba(0,0,0,.62);display:none;z-index:20;padding:20px;overflow:auto}
.overlay.show{display:block}
.modal{max-width:780px;margin:20px auto;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px 26px 28px}
.modal h2{font-size:17px;margin:0;text-transform:none;letter-spacing:0;color:var(--fg)}
.modal h3{font-size:12px;text-transform:uppercase;letter-spacing:.7px;color:var(--accent);margin:22px 0 8px}
.modal p,.modal li{color:#cbd4e1;font-size:13px}
.modal code{font-family:var(--mono);background:var(--panel2);border:1px solid var(--line);border-radius:5px;padding:1px 5px;font-size:12px}
.modal ol,.modal ul{padding-left:20px;margin:8px 0}.modal li{margin:4px 0}
.modal table{width:100%;border-collapse:collapse;margin-top:6px}
.modal .closebtn{float:right}.modal .lead{color:var(--mut);margin:6px 0 0}
.modal b.g{color:var(--ok)}.modal b.a{color:var(--warn)}.modal b.r{color:var(--bad)}
.feed{display:flex;flex-direction:column;gap:9px;max-height:380px;overflow:auto;margin-top:4px}
.msg{border-left:2px solid var(--line);padding:1px 0 2px 10px}
.who{font-size:11px;text-transform:uppercase;letter-spacing:.5px;color:var(--accent);font-weight:700}
.mtext{font-size:12px;color:#c6d0df;white-space:pre-wrap;word-break:break-word;font-family:var(--mono);margin-top:2px}
.statline{display:flex;gap:20px;flex-wrap:wrap;margin-bottom:10px}
.statline .tag b{color:var(--fg);font-weight:600}
</style></head><body>
<header>
  <h1>Bug-Bounty Rig</h1>
  <span id="statePill" class="badge b-mut">loading…</span>
  <span style="flex:1"></span>
  <span class="tag">job</span>
  <select id="jobsel"></select>
  <span class="tag">program</span>
  <select id="prog"></select>
  <button id="btnConfigure" class="go" title="make configure PROGRAM=… (clears prior approval)">Apply / Configure</button>
  <button data-act="new_job">New job</button>
  <button id="btnHelp" title="How everything works">Help</button>
  <span id="err"></span>
</header>
<div class="wrap">
  <div class="card"><h2>Job workflow</h2>
    <div class="row"><span class="k">Phase</span><span class="v" id="wf-phase">—</span></div>
    <div class="row"><span class="k">Workflow</span><span class="v mono" id="wf-id">—</span></div>
    <div class="row"><span class="k">Thread</span><span class="v mono" id="wf-thread">—</span></div>
    <div class="row"><span class="k">Run</span><span class="v mono" id="wf-run">—</span></div>
    <div class="row"><span class="k">Shared worker service</span><span class="v" id="wf-worker">—</span></div>
    <div id="wf-reason" class="muted" style="margin:8px 0 10px;font-size:12px"></div>
    <div class="btns">
      <button class="go" data-act="start">Start job</button>
      <button class="danger" data-act="stop">Stop job</button>
      <button data-act="service_install">Install worker</button>
      <button data-act="service_start">Start worker</button>
    </div>
  </div>

  <div class="card"><h2>Containers</h2>
    <table><thead><tr><th>Service</th><th>State</th><th>Health</th></tr></thead>
      <tbody id="ps"><tr><td colspan="3" class="muted">—</td></tr></tbody></table>
    <div class="btns" style="margin-top:12px">
      <button class="go" data-act="up">Stack up</button>
      <button class="danger" data-act="stack_stop">Stack stop</button>
      <button data-act="build">Build</button>
      <button data-act="pull">Pull images</button>
    </div>
  </div>

  <div class="card"><h2>Scope &amp; approval</h2>
    <div class="row"><span class="k">Engagement</span><span class="v" id="roe-name">—</span></div>
    <div class="row"><span class="k">Type</span><span class="v" id="roe-type">—</span></div>
    <div class="row"><span class="k">Window</span><span class="v" id="roe-win" style="font-size:12px">—</span></div>
    <div class="row"><span class="k">Approval</span><span class="v" id="roe-appr">—</span></div>
    <div class="row"><span class="k">Stop after verified</span><span class="v" id="roe-stop">—</span></div>
    <div style="margin:10px 0 4px"><span class="tag">in scope</span><div id="roe-scope"></div></div>
    <div class="btns" style="margin-top:12px">
      <button data-act="preflight">Preflight</button>
      <button data-act="provider_check">Provider check</button>
      <button class="go" id="btnApprove" data-act="approve">Approve RoE</button>
    </div>
  </div>

  <div class="card"><h2>Evidence</h2>
    <div class="row"><span class="k">Findings</span><span class="v" id="ev-find">—</span></div>
    <div class="row"><span class="k">Verified</span><span class="v" id="ev-ver">—</span></div>
    <div class="row"><span class="k">Draft reports</span><span class="v" id="ev-rep">—</span></div>
    <div id="sv-sum" class="mono muted" style="margin-top:10px;max-height:150px;overflow:auto;white-space:pre-wrap"></div>
  </div>

  <div class="card full"><h2>Agent activity <span id="agent-badge" class="badge b-mut" style="margin-left:8px"></span></h2>
    <div id="agent-body"><span class="muted">—</span></div>
  </div>

  <div class="card full"><h2>Job output <span id="job-badge" class="badge b-mut" style="margin-left:8px"></span></h2>
    <pre id="joblog">No job run yet this session.</pre>
  </div>
</div>

<div class="overlay" id="help">
 <div class="modal">
  <button class="closebtn" id="btnHelpClose">Close</button>
  <h2>How the rig works</h2>
  <p class="lead">This console is the operator's remote control. It shows live status and runs the
  same <code>make</code> targets you'd run by hand &mdash; it adds no new capability and never bypasses the
  scope or approval gates.</p>

  <h3>Run a job</h3>
  <ol>
   <li>Create or select a job, configure its scope, then start its stack.</li>
   <li>Inspect and approve live scope. Preflight checks authorization and isolation.</li>
   <li>Start the local Temporal service and shared worker, then choose <b>Start job</b>.</li>
   <li>Temporal monitors Decepticon and displays saved reports for human review.</li>
  </ol>
  <p><b>Stop job</b> requests interruption of that job's saved run. Check the workflow result
  for confirmation. <b>Stack stop</b> stops only the selected job's containers.</p>
  <p>The worker serves all jobs. Selecting a different job does not redirect a running job.
  Model calls and target testing begin when a submitted job reaches the worker.</p>
  <p>Report readiness uses saved status markers; inspect the evidence before approving a report.
  Nothing submits reports externally. Provider check makes a real model call.</p>
 </div>
</div>
<script>
const $=s=>document.querySelector(s);
let selTouched=false;
let selectedJob=new URLSearchParams(location.search).get('job')||'';
$('#jobsel').addEventListener('change',()=>{selectedJob=$('#jobsel').value;selTouched=false;refresh();});
$('#prog').addEventListener('change',()=>{selTouched=true;});
function pill(el,text,cls){el.textContent=text;el.className='badge '+cls;}
function esc(s){return (s==null?'':String(s)).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}
async function act(action){
  const program=$('#prog').value;
  if(action==='approve'&&!confirm('Approve the compiled RoE for '+program+'?\\nThis authorizes red-team actions within the recorded scope.'))return;
  if(action==='configure'&&program!=='local-lab'&&!confirm('Configure '+program+'?\\nThis regenerates roe.json and CLEARS any prior approval.'))return;
  $('#err').textContent='';
  try{
    const r=await fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action,program,job_id:$('#jobsel').value||null})});
    const j=await r.json();
    if(!r.ok){$('#err').textContent=j.error||('error '+r.status);}
    else if(action==='new_job'){selectedJob='';selTouched=false;}
  }catch(e){$('#err').textContent=String(e);}
  refresh();
}
document.querySelectorAll('button[data-act]').forEach(b=>b.addEventListener('click',()=>act(b.dataset.act)));
$('#btnConfigure').addEventListener('click',()=>act('configure'));
const help=$('#help');
$('#btnHelp').addEventListener('click',()=>help.classList.add('show'));
$('#btnHelpClose').addEventListener('click',()=>help.classList.remove('show'));
help.addEventListener('click',e=>{if(e.target===help)help.classList.remove('show');});
document.addEventListener('keydown',e=>{if(e.key==='Escape')help.classList.remove('show');});
function renderAgent(a){
  const badge=$('#agent-badge'),body=$('#agent-body');
  if(!a||!a.available){pill(badge,'offline','b-mut');
    body.innerHTML='<span class="muted">LangGraph agent API not reachable — stack is down or not started yet.</span>';return;}
  if(!a.thread){pill(badge,'no engagement','b-mut');
    body.innerHTML='<span class="muted">No engagement thread yet. Choose Start job after the stack and Temporal worker are ready.</span>';return;}
  const rs=a.run_status||'idle';
  pill(badge,rs,(rs==='running'||rs==='pending')?'b-warn':(rs==='error'?'b-bad':'b-ok'));
  let h='<div class="statline">';
  h+='<span class="tag">run <b>'+esc(rs)+'</b></span>';
  h+='<span class="tag">messages <b>'+(a.messages||0)+'</b></span>';
  h+='<span class="tag">active node <b>'+((a.tasks&&a.tasks.length)?esc(a.tasks.join(', ')):'none')+'</b></span>';
  h+='</div>';
  if(a.agents&&a.agents.length){h+='<div style="margin-bottom:10px">';
    a.agents.forEach(p=>{h+='<span class="chip">'+esc(p[0])+' · '+p[1]+'</span>';});h+='</div>';}
  if(a.recent&&a.recent.length){h+='<div class="feed">';
    a.recent.forEach(m=>{const who=esc(m.name||m.role);
      const tools=(m.tools&&m.tools.length)?' <span class="muted">→ '+esc(m.tools.join(', '))+'</span>':'';
      h+='<div class="msg"><div class="who">'+who+tools+'</div>'+
         (m.text?'<div class="mtext">'+esc(m.text)+'</div>':'')+'</div>';});
    h+='</div>';}
  else{h+='<span class="muted">Thread open; no agent messages yet.</span>';}
  body.innerHTML=h;
}
function render(s){
  const wf=s.workflow||{};
  const phase=wf.phase||'unknown';
  let cls='b-mut';
  if(['launching','checking','waiting'].includes(phase))cls='b-ok';
  if(['ready_for_review','stopping'].includes(phase))cls='b-warn';
  if(['needs_attention','failed','stalled','timed_out','unavailable'].includes(phase))cls='b-bad';
  pill($('#statePill'),phase,cls);
  const jobsel=$('#jobsel');
  jobsel.innerHTML='';
  if(!(s.jobs||[]).length){const o=document.createElement('option');o.value='';o.textContent='not configured';jobsel.appendChild(o);}
  (s.jobs||[]).forEach(j=>{const o=document.createElement('option');o.value=j.id;o.textContent=j.id+' / '+j.program;jobsel.appendChild(o);});
  jobsel.value=s.active_job||'';
  // program select
  const sel=$('#prog');
  if(sel.options.length!==s.programs.length||sel.dataset.active!==s.active_program){
    sel.innerHTML='';s.programs.forEach(p=>{const o=document.createElement('option');o.value=o.textContent=p;sel.appendChild(o);});
    sel.dataset.active=s.active_program;
  }
  if(!selTouched)sel.value=s.active_program;
  $('#wf-phase').textContent=phase;
  $('#wf-id').textContent=wf.workflow_id||'—';
  $('#wf-thread').textContent=wf.thread_id||'—';
  $('#wf-run').textContent=wf.run_id||'—';
  const worker=s.worker||{};
  $('#wf-worker').textContent=worker.loaded?'loaded':'not loaded (or running in a terminal)';
  $('#wf-reason').textContent=(wf.reason||'')+(wf.stop_confirmed===false?' Stop not confirmed.':'');
  $('#sv-sum').textContent=(wf.reports||[]).join(String.fromCharCode(10));
  // containers
  const tb=$('#ps');const c=s.compose||{};
  if(c.error){tb.innerHTML='<tr><td colspan=3 class="muted">'+esc(c.error)+'</td></tr>';}
  else if(!c.services||!c.services.length){tb.innerHTML='<tr><td colspan=3 class="muted">no containers</td></tr>';}
  else{tb.innerHTML=c.services.map(x=>{const up=(x.state||'').includes('running');
    const h=(x.health||'').toLowerCase();let hc=h==='healthy'?'var(--ok)':(h==='unhealthy'?'var(--bad)':'var(--mut)');
    return '<tr><td class="mono">'+esc(x.name)+'</td><td><span class="dot" style="background:'+(up?'var(--ok)':'var(--bad)')+'"></span>'+esc(x.state||'')+
      '</td><td style="color:'+hc+'">'+esc(x.health||'—')+'</td></tr>';}).join('');}
  // roe
  const r=s.roe||{};
  $('#roe-name').textContent=r.engagement_name||(r.present?'—':'not configured');
  $('#roe-type').textContent=r.engagement_type||'—';
  $('#roe-win').textContent=r.testing_window||'—';
  $('#roe-stop').textContent=r.stop_after??'—';
  const ap=$('#roe-appr');
  if(!r.present){pill(ap,'none','b-mut');}
  else if(r.approved){pill(ap,'approved','b-ok');}
  else{pill(ap,'not approved','b-warn');}
  $('#roe-scope').innerHTML=(r.in_scope||[]).map(t=>'<span class="chip">'+esc(t)+'</span>').join('')||'<span class="muted">—</span>';
  // evidence
  const e=s.evidence||{};
  $('#ev-find').textContent=e.findings??'—';
  $('#ev-ver').textContent=e.verified??'—';
  $('#ev-rep').textContent=e.reports??'—';
  renderAgent(s.agent);
  // job
  const jb=$('#job-badge'),jl=$('#joblog');
  if(s.job){const running=s.job.status==='running';
    pill(jb,s.job.action+(running?' · running':(' · exit '+s.job.returncode)),running?'b-warn':(s.job.returncode?'b-bad':'b-ok'));
    jl.textContent=s.job.tail||'(no output yet)';}
  else{pill(jb,'idle','b-mut');}
  // disable action buttons while a job runs
  const busy=s.job&&s.job.status==='running';
  document.querySelectorAll('button[data-act]').forEach(b=>{
    if(b.dataset.act==='stop')return;b.disabled=busy;});
  $('#btnConfigure').disabled=busy;
}
let timer=null;
async function refresh(){
  try{const r=await fetch('/api/status'+(selectedJob?'?job='+encodeURIComponent(selectedJob):''));if(r.status===401){location.href='/';return;}
    const s=await r.json();render(s);$('#err').textContent='';}
  catch(e){$('#err').textContent='status error: '+e;}
}
refresh();timer=setInterval(refresh,3000);
</script></body></html>"""

UNAUTH = """<!doctype html><meta charset=utf-8><title>Bug-Bounty Rig</title>
<body style="font-family:-apple-system,sans-serif;background:#0c0e12;color:#e7ecf3;padding:40px;max-width:560px;margin:auto">
<h2>Bug-Bounty Rig &mdash; locked</h2>
<p style="color:#8b97ab">Open this console with the token link printed by
<code>make panel</code> in the terminal, for example
<code>http://&lt;tailscale-ip&gt;:PORT/?token=&hellip;</code></p></body>"""


class Handler(BaseHTTPRequestHandler):
    server_version = 'bbpanel'
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype='application/json', extra=None):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        try:
            cookie = http.cookies.SimpleCookie(self.headers.get('Cookie', ''))
        except http.cookies.CookieError:
            return False
        if 'bbtoken' in cookie and secretslib.compare_digest(cookie['bbtoken'].value.encode(), self.server.token.encode()):
            return True
        header = self.headers.get('X-Panel-Token', '')
        return bool(header) and secretslib.compare_digest(header.encode(), self.server.token.encode())

    def _dashboard(self, method, path, payload=None):
        from dashboard.api import DashboardAPI
        from dashboard.catalog import DashboardError
        if not self._authed():
            self._send(401, json.dumps({'error': 'Sign in using the panel link.', 'code': 'UNAUTHORIZED'}))
            return
        with JOB_LOCK:
            if not hasattr(self.server, 'dashboard'):
                self.server.dashboard = DashboardAPI(ROOT, workflow_state,
                    lambda job: start_action('stop', job.program, job.id))
        try:
            code, result = self.server.dashboard.dispatch(method, path, payload)
            self._send(code, json.dumps(result))
        except DashboardError as error:
            self._send(error.status, json.dumps({'error': error.message, 'code': error.code}))
        except Exception as error:
            from dashboard.diagnostics import record
            record(ROOT, method, path, error)
            self._send(503, json.dumps({'error': 'Local job information is temporarily unavailable.', 'code': 'STATUS_UNAVAILABLE'}))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path.startswith('/api/dashboard/'):
            self._dashboard('GET', path)
            return
        if path in ('/', '/legacy') or path.startswith('/assets/'):
            from dashboard.static import asset
            from dashboard.catalog import DashboardError
            qs = urllib.parse.parse_qs(parsed.query)
            tok = (qs.get('token') or [''])[0]
            if tok and secretslib.compare_digest(tok.encode(), self.server.token.encode()):
                cookie = 'bbtoken=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=2592000' % self.server.token
                self._send(303, b'', extra={'Set-Cookie': cookie, 'Location': parsed.path})
                return
            if self._authed():
                try:
                    content, mime = (PAGE, 'text/html; charset=utf-8') if path == '/legacy' else asset(ROOT, path)
                    self._send(200, content, mime, {'X-Content-Type-Options': 'nosniff',
                        'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"} if path != '/legacy' else {})
                except DashboardError:
                    self._send(404, 'Not found', 'text/plain')
                return
            self._send(401, UNAUTH, 'text/html; charset=utf-8')
            return
        if path == '/api/status':
            if not self._authed():
                self._send(401, json.dumps({'error': 'unauthorized'}))
                return
            try:
                job_id = (urllib.parse.parse_qs(parsed.query).get('job') or [None])[0]
                self._send(200, json.dumps(build_status(jobs.selected(ROOT, job_id))))
            except Exception as exc:  # status must never 500 the UI into a loop
                self._send(200, json.dumps({'error': str(exc)[:300], 'now': now()}))
            return
        self._send(404, json.dumps({'error': 'not found'}))

    def do_POST(self):
        dashboard = self.path.startswith('/api/dashboard/')
        if self.path != '/api/action' and not dashboard:
            self._send(404, json.dumps({'error': 'not found'}))
            return
        if not self._authed():
            self._send(401, json.dumps({'error': 'unauthorized'}))
            return
        origin = self.headers.get('Origin')
        if origin and urllib.parse.urlsplit(origin).netloc != self.headers.get('Host'):
            self._send(403, json.dumps({'error': 'Cross-origin actions are blocked.'}))
            return
        try:
            if self.headers.get('Transfer-Encoding'): raise ValueError('chunked bodies are not accepted')
            length = int(self.headers.get('Content-Length', 0) or 0)
            if not 0 <= length <= 16384: raise ValueError('body too large')
            if self.headers.get_content_type() != 'application/json': raise ValueError('json required')
            payload = json.loads(self.rfile.read(length) or b'{}')
        except ValueError:
            self.close_connection = True
            self._send(400, json.dumps({'error': 'bad json'}))
            return
        if not isinstance(payload, dict):
            self._send(400, json.dumps({'error': 'Expected a JSON object.'}))
            return
        if dashboard:
            self._dashboard('POST', self.path, payload)
            return
        action = str(payload.get('action', ''))
        program = str(payload.get('program') or active_program())
        code, body = start_action(action, program, payload.get('job_id'))
        self._send(code, json.dumps(body))


def tailscale_ip():
    try:
        out = subprocess.run(['tailscale', 'ip', '-4'], capture_output=True, text=True, timeout=5)
        ip = out.stdout.strip().splitlines()[0].strip() if out.stdout.strip() else ''
        return ip or None
    except (OSError, subprocess.SubprocessError, IndexError):
        return None


def main():
    parser = argparse.ArgumentParser(description='Operator control panel for the bug-bounty rig.')
    parser.add_argument('--host', default=None, help='bind address (default: Tailscale IPv4, else 127.0.0.1)')
    parser.add_argument('--port', type=int, default=8787)
    args = parser.parse_args()
    host = args.host or tailscale_ip() or '127.0.0.1'
    token = load_token()
    server = ThreadingHTTPServer((host, args.port), Handler)
    server.token = token
    url = f'http://{host}:{args.port}/?token={token}'
    print('Bug-bounty control panel')
    print('  bind:  ', f'{host}:{args.port}')
    print('  open:  ', url)
    if host not in ('127.0.0.1', 'localhost') and tailscale_ip():
        print('  (reachable from any device on your tailnet)')
    print('  token: ', TOKEN_FILE)
    print('Ctrl-C to stop.')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nstopped.')


if __name__ == '__main__':
    main()
