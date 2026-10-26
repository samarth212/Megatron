#!/usr/bin/env python3
"""Local control panel for the bug-bounty rig, reachable over Tailscale.

A single stdlib HTTP server that shows live status and runs the *existing*
make targets. It adds no new capability: every action maps to a Makefile
target or a supervise/service subcommand the operator already runs by hand,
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
import html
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

ROOT = pathlib.Path(__file__).resolve().parents[1]
LOCAL = ROOT / '.local'
JOBS = LOCAL / 'panel' / 'jobs'
TOKEN_FILE = LOCAL / 'secrets' / 'panel.token'
DOCKER = shutil.which('docker') or '/usr/local/bin/docker'

# Long-running targets run as a background job whose output is tailed in the UI.
# Fast controls run inline. Nothing here accepts a free-form command.
MAKE_ACTIONS = {'configure', 'build', 'pull', 'up', 'preflight', 'provider_check', 'approve', 'tick', 'stop', 'new_job'}
MAKE_TARGET = {'provider_check': 'provider-check', 'new_job':'configure'}
FAST_ACTIONS = {
    'pause': [sys.executable, 'scripts/supervise.py', 'pause'],
    'resume': [sys.executable, 'scripts/supervise.py', 'resume'],
    'service_install': [sys.executable, 'scripts/service.py', 'install'],
    'service_start': [sys.executable, 'scripts/service.py', 'start'],
    'service_stop': [sys.executable, 'scripts/service.py', 'stop'],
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


def supervisor_state(job=None):
    job = job or jobs.selected(ROOT)
    path = job.supervisor / 'state.json'
    if not path.is_file():
        return {}
    try:
        state = json.loads(path.read_text())
        if job.id and state.get('job_id') != job.id:
            return {'phase':'needs_attention', 'reason':'state belongs to another job'}
        return state
    except (OSError, ValueError):
        return {}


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
    import re
    for f in findings:
        try:
            if re.search(r'^verification_status:\s*verified\s*$', f.read_text(errors='replace'), re.M):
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


def supervisor_turn(job=None):
    """Latest OpenCode supervisory turn: tools used and a text tail."""
    job = job or jobs.selected(ROOT)
    logs = sorted(job.supervisor.glob('turn-*.jsonl')) if job.supervisor.is_dir() else []
    if not logs:
        return None
    path = logs[-1]
    texts, tools, errors = [], [], 0
    try:
        for line in path.read_text(errors='replace').splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            part = ev.get('part', {}) if isinstance(ev.get('part'), dict) else {}
            kind = ev.get('type')
            if kind == 'text':
                texts.append(part.get('text', ''))
            elif kind == 'tool_use':
                tools.append(part.get('tool', ''))
            elif kind == 'error':
                errors += 1
    except OSError:
        return None
    return {'name': path.stem, 'tools': [t for t in tools if t], 'errors': errors,
            'text': ''.join(texts)[-1500:]}


def service_status(job=None):
    job = job or jobs.selected(ROOT)
    command = [sys.executable, 'scripts/service.py', 'status'] + (['--job', job.id] if job.id else [])
    out = subprocess.run(command,
                         cwd=ROOT, capture_output=True, text=True, timeout=15)
    text = (out.stdout + out.stderr).strip()
    loaded = 'not loaded' not in text.lower() and bool(text)
    return {'loaded': loaded, 'detail': text[:400]}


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
    state = supervisor_state(job)
    return {
        'now': now(),
        'active_program': name,
        'active_job':job.id,
        'jobs':list_jobs(),
        'profile': profile_for(name),
        'programs': list_programs(),
        'supervisor': {
            'phase': state.get('phase'),
            'turns': state.get('turns'),
            'failures': state.get('failures'),
            'reason': state.get('reason'),
            'next_tick': state.get('next_tick'),
            'updated_at': state.get('updated_at'),
            'thread_id': state.get('thread_id'),
            'last_summary': (state.get('last_summary') or '')[-4000:],
            'reports': state.get('reports'),
        },
        'turn': supervisor_turn(job),
        'agent': agent_activity(name, job),
        'service': service_status(job),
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
    return list(FAST_ACTIONS[action]) + (['--job', job.id] if job.id else [])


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
  <div class="card"><h2>Supervisor</h2>
    <div class="row"><span class="k">Phase</span><span class="v" id="sv-phase">—</span></div>
    <div class="row"><span class="k">Turns / Failures</span><span class="v" id="sv-turns">—</span></div>
    <div class="row"><span class="k">Next tick</span><span class="v" id="sv-next">—</span></div>
    <div class="row"><span class="k">launchd service</span><span class="v" id="sv-svc">—</span></div>
    <div class="row"><span class="k">Updated</span><span class="v mono" id="sv-upd">—</span></div>
    <div class="row"><span class="k">Last turn (OpenCode)</span><span class="v" id="sv-turn">—</span></div>
    <div id="sv-reason" class="muted" style="margin:8px 0 10px;font-size:12px"></div>
    <div class="btns">
      <button class="go" data-act="service_install">Install service</button>
      <button class="go" data-act="service_start">Start</button>
      <button data-act="tick">Tick once</button>
      <button data-act="pause">Pause</button>
      <button class="go" data-act="resume">Resume</button>
      <button class="danger" data-act="service_stop">Stop service</button>
    </div>
  </div>

  <div class="card"><h2>Containers</h2>
    <table><thead><tr><th>Service</th><th>State</th><th>Health</th></tr></thead>
      <tbody id="ps"><tr><td colspan="3" class="muted">—</td></tr></tbody></table>
    <div class="btns" style="margin-top:12px">
      <button class="go" data-act="up">Stack up</button>
      <button class="danger" data-act="stop">Stack stop</button>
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

  <h3>The moving parts</h3>
  <ul>
   <li><b>This panel</b> reads status (controller state, scope, container health, evidence) and runs one
       allowlisted action at a time.</li>
   <li><b>Controller</b> (run under launchd) keeps the engagement alive, ticking every ~15s, and wakes the
       agent only when a decision is needed. It never tests a target itself.</li>
   <li><b>OpenCode</b> makes one bounded decision per turn; <b>Decepticon</b> does the actual investigation,
       verification and report drafting. Evidence lands in <code>.local/jobs/&lt;job-id&gt;/engagement/</code>.</li>
  </ul>
  <p>The panel and the controller talk only through files and <code>make</code>/<code>service</code> commands,
  so either can run without the other.</p>

  <h3>Dashboard panels</h3>
  <table>
   <tr><td><b>State pill</b></td><td>Controller phase: <b class="g">ready / supervising / monitoring</b>,
       <b class="a">retry_wait / report_review</b>, <b class="r">needs_attention / paused</b>.</td></tr>
   <tr><td><b>Supervisor</b></td><td>Phase, turns/failures, next-tick countdown, launchd service state, last turn summary.</td></tr>
   <tr><td><b>Containers</b></td><td><code>docker compose ps</code> for the active profile. Shows a connection error until the Docker daemon is up.</td></tr>
   <tr><td><b>Scope &amp; approval</b></td><td>Compiled engagement, window, in-scope targets, and whether <code>roe.json</code> is approved (exact-byte match).</td></tr>
   <tr><td><b>Evidence</b></td><td>Findings, how many are <code>verified</code>, and draft reports saved.</td></tr>
   <tr><td><b>Agent activity</b></td><td>The live Decepticon run from the LangGraph API: run status, message count, the active graph node, which subagents (e.g. <code>finding_verifier</code>, <code>finding_reporter</code>) have been working, and a feed of the most recent agent messages and tool calls. The Supervisor card's &ldquo;Last turn&rdquo; shows the OpenCode supervisor's own tool use.</td></tr>
   <tr><td><b>Job output</b></td><td>Live tail of the last panel action. Controllers for other jobs keep running.</td></tr>
  </table>

  <h3>First time for a program (or after any scope change)</h3>
  <p>Select an existing job, or pick a program and click New job. Then:</p>
  <ol>
   <li><b>Apply / Configure</b> &mdash; compiles <code>roe.json</code>. For a live program this <b class="a">clears any prior approval</b>.</li>
   <li><b>Stack up</b> &mdash; starts the pinned containers. Needs the Docker daemon first (<code>colima start</code>).</li>
   <li><b>Approve RoE</b> &mdash; read the in-scope list, then approve. This authorizes red-team actions within that scope; the pill turns green.</li>
   <li><b>Preflight</b> &mdash; verifies authorization, isolation, mounts, firewall. It <b class="r">fails closed</b> &mdash; fix anything red first.</li>
   <li><b>Provider check</b> (once) &mdash; confirms the model provider does tool-calling.</li>
  </ol>
  <p class="muted">Build / Pull images are one-time setup, usually done from the terminal; they're here for convenience but take a while.</p>

  <h3>Running it</h3>
  <ul>
   <li><b>Install service</b> then <b>Start</b> &mdash; loads the launchd controller so it ticks on its own and survives reboots. The normal &ldquo;run it&rdquo; path.</li>
   <li><b>Tick once</b> &mdash; one controller pass <i>now</i>: re-checks scope, reads progress, and if a decision is needed runs one bounded (&le;15 min) supervisory turn. It does real work against the <b>active</b> program's scope &mdash; not a status refresh.</li>
   <li><b>Pause / Resume</b> &mdash; queued; applied on the next tick (an in-flight model call finishes first).</li>
   <li><b>Stop service</b> &mdash; unloads the controller (containers keep running). <b>Stack stop</b> &mdash; stops containers; evidence is preserved.</li>
  </ul>

  <h3>How it finishes</h3>
  <p>Completion is read from saved files, never from model prose: once a draft report exists and enough findings
  are marked <code>verification_status: verified</code> (the RoE's <code>stop_after_verified_findings</code>), the
  pill moves to <b class="a">report_review</b>. <b>Nothing is ever submitted automatically</b> &mdash; drafts stay
  local for you to review and send by hand.</p>

  <h3>Safety</h3>
  <ul>
   <li>Only a fixed allowlist of actions runs; free-form commands are rejected.</li>
   <li>Secret file contents (<code>stack.env</code>, <code>provider.json</code>, <code>runtime.json</code>) are never returned to the browser. Scope is shown because it's authorization, not a credential.</li>
   <li>Anyone on your tailnet with the token link can drive the rig, including Approve. Rotate by deleting <code>.local/secrets/panel.token</code> and relaunching.</li>
  </ul>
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
function fmtNext(ts){if(!ts)return '—';const d=ts*1000-Date.now();
  if(d<=0)return 'due';return 'in '+Math.round(d/1000)+'s';}
function renderAgent(a){
  const badge=$('#agent-badge'),body=$('#agent-body');
  if(!a||!a.available){pill(badge,'offline','b-mut');
    body.innerHTML='<span class="muted">LangGraph agent API not reachable — stack is down or not started yet.</span>';return;}
  if(!a.thread){pill(badge,'no engagement','b-mut');
    body.innerHTML='<span class="muted">No engagement thread yet. Start the service or Tick once to launch one.</span>';return;}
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
  const sv=s.supervisor||{};
  const phase=sv.phase||'unknown';
  let cls='b-mut';
  if(['supervising','monitoring','ready'].includes(phase))cls='b-ok';
  if(['retry_wait','report_review'].includes(phase))cls='b-warn';
  if(['needs_attention','paused'].includes(phase))cls='b-bad';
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
  $('#sv-phase').textContent=phase;
  $('#sv-turns').textContent=(sv.turns??'—')+' / '+(sv.failures??'—');
  $('#sv-next').textContent=fmtNext(sv.next_tick);
  const svc=s.service||{};
  $('#sv-svc').innerHTML='<span class="dot" style="background:'+(svc.loaded?'var(--ok)':'var(--mut)')+'"></span>'+(svc.loaded?'loaded':'not loaded');
  $('#sv-upd').textContent=sv.updated_at?sv.updated_at.replace('T',' ').slice(0,19):'—';
  const tn=s.turn;
  $('#sv-turn').textContent=tn?(tn.name.replace('turn-','#')+' · '+tn.tools.length+' tools'+(tn.errors?(' · '+tn.errors+' err'):'')):'—';
  $('#sv-reason').textContent=sv.reason?('⚠ '+sv.reason):'';
  $('#sv-sum').textContent=sv.last_summary||'';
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
    if(['pause','resume','service_stop'].includes(b.dataset.act))return;b.disabled=busy;});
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
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        cookie = http.cookies.SimpleCookie(self.headers.get('Cookie', ''))
        if 'bbtoken' in cookie and secretslib.compare_digest(cookie['bbtoken'].value, self.server.token):
            return True
        header = self.headers.get('X-Panel-Token', '')
        return bool(header) and secretslib.compare_digest(header, self.server.token)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == '/':
            qs = urllib.parse.parse_qs(parsed.query)
            tok = (qs.get('token') or [''])[0]
            if tok and secretslib.compare_digest(tok, self.server.token):
                cookie = 'bbtoken=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=2592000' % self.server.token
                self._send(200, PAGE, 'text/html; charset=utf-8', {'Set-Cookie': cookie})
                return
            if self._authed():
                self._send(200, PAGE, 'text/html; charset=utf-8')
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
        if self.path != '/api/action':
            self._send(404, json.dumps({'error': 'not found'}))
            return
        if not self._authed():
            self._send(401, json.dumps({'error': 'unauthorized'}))
            return
        length = int(self.headers.get('Content-Length', 0) or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b'{}')
        except ValueError:
            self._send(400, json.dumps({'error': 'bad json'}))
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
