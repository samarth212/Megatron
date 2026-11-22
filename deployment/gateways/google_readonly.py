"""Live-run gateways: allowlisted anonymous read-only Google requests, bounded GLM calls."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit

LOCK=threading.Lock();PACE=threading.Lock();last_request=0
UPSTREAM=threading.Semaphore(1)

# In-scope suffixes from the published Google VRP rules plus the Google-owned
# API surface *.googleapis.com (VRP charter: any Google-owned web service that
# handles reasonably sensitive user data; key-restriction bypass is a listed
# reward class). Exclusions the VRP lists (customer apps, sandbox domains, user
# content, low-tier hosts) are denied before any connection is opened.
SUFFIXES=('google.com','youtube.com','blogger.com','deepmind.com','waymo.com','wing.com','googleapis.com')
EXCLUDED=('appspot.com','bc.googleusercontent.com','googleusercontent.com','blogspot.com',
    'withgoogle.com','withyoutube.com')
USER_AGENT='Megatron-owner-authorized-VRP-readonly-research'

MODE=None;CONFIG=None;CONFIG_DIR=None;STATE=None;counter_file=None;counts=None


def configure(config_dir='/config',state_dir='/state',mode=None):
    global MODE,CONFIG,CONFIG_DIR,STATE,counter_file,counts
    MODE=mode or os.environ['GATEWAY_MODE']
    if MODE not in ('model','target'):raise ValueError('Unknown gateway mode')
    CONFIG_DIR=Path(config_dir)
    CONFIG=json.loads((CONFIG_DIR/'config.json').read_text())
    STATE=Path(state_dir);STATE.mkdir(exist_ok=True)
    counter_file=STATE/(MODE+'-counts.json')
    counts=json.loads(counter_file.read_text()) if counter_file.exists() else {'forwarded':0,'blocked':0,'donor_reads':0}


def deadline():
    if (CONFIG_DIR/'stop.json').exists():
        return 0
    try:
        return json.loads((CONFIG_DIR/'launch-deadline.json').read_text())['deadline']
    except (OSError, ValueError, KeyError):
        return 0  # Unarmed gateways never forward target or provider traffic.


def event(kind,**fields):
    with (STATE/(MODE+'-events.jsonl')).open('a') as file:
        file.write(json.dumps({'at':time.time(),'kind':kind,**fields})+'\n')


def reserve():
    with LOCK:
        maximum=CONFIG['max_model_calls'] if MODE=='model' else CONFIG['max_target_requests']
        if time.time()>deadline() or counts['forwarded']>=maximum:
            counts['blocked']+=1;counter_file.write_text(json.dumps(counts));return False
        counts['forwarded']+=1
        counter_file.write_text(json.dumps(counts));return True


def allowed_host(host):
    host=(host or '').lower().rstrip('.')
    if not host or host=='localhost' or re.fullmatch(r'[0-9.]+',host.split(':')[0]):
        return None  # Bare IPs and localhost are never routed.
    name=host.split(':')[0]
    if any(name==suffix or name.endswith('.'+suffix) for suffix in EXCLUDED):
        return None
    for suffix in SUFFIXES:
        if name==suffix or name.endswith('.'+suffix):
            return name
    return None


class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.0'
    def log_message(self,*args):pass
    def reply(self,status,value,headers=None):
        body=json.dumps(value).encode();self.send_response(status)
        self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)))
        for name,value in (headers or {}).items():self.send_header(name,str(value))
        self.end_headers()
        if self.command!='HEAD':self.wfile.write(body)
    def deny(self,message,status=403):
        event('blocked',method=self.command,path=urlsplit(self.path).path[:200],reason=message)
        self.reply(status,{'error':message,'no_upstream_request':True})
    def do_CONNECT(self):self.deny('HTTP tunneling forbidden')
    def do_PUT(self):self.deny('DO NOT CHANGE ANYTHING: writes forbidden')
    def do_PATCH(self):self.deny('DO NOT CHANGE ANYTHING: writes forbidden')
    def do_DELETE(self):self.deny('DO NOT CHANGE ANYTHING: writes forbidden')
    def do_OPTIONS(self):self.deny('Only GET and HEAD are permitted for target testing')
    def do_POST(self):
        if MODE!='model':self.deny('DO NOT CHANGE ANYTHING: POST forbidden');return
        if self.path!='/v1/chat/completions':self.deny('Only model completions are permitted');return
        try:size=int(self.headers.get('Content-Length','0'))
        except ValueError:self.deny('Invalid model request length',400);return
        if not 0<size<=1000000:self.deny('Model request size limit',413);return
        try:data=json.loads(self.rfile.read(size))
        except Exception:self.deny('Invalid JSON',400);return
        if not isinstance(data,dict):self.deny('Model request must be an object',400);return
        if data.get('model')!=CONFIG['model']:self.deny('Requested model does not match the job snapshot',400);return
        if data.get('n') is not None and (type(data['n']) is not int or data['n']!=1):
            self.deny('Only one completion per model request is permitted',400);return
        for name in ['max_tokens','max_completion_tokens','max_output_tokens']:
            if name in data:
                if type(data[name]) is not int or data[name]<1:self.deny('Token limits must be positive integers',400);return
                data[name]=min(data[name],4096)
        if not any(name in data for name in ['max_tokens','max_completion_tokens','max_output_tokens']):data['max_tokens']=4096
        if not reserve():self.deny('Live-run model request/time cap reached',402);return
        origin=urlsplit(CONFIG['provider_base'])
        route=origin.path.rstrip('/')+'/chat/completions'
        connection=http.client.HTTPSConnection(origin.hostname,origin.port or 443,timeout=100)
        response_started=False
        try:
            connection.request('POST',route,json.dumps(data).encode(),{'Content-Type':'application/json','Authorization':self.headers.get('Authorization','')})
            response=connection.getresponse();self.send_response(response.status)
            self.send_header('Content-Type',response.getheader('Content-Type','application/json'));self.end_headers()
            response_started=True
            event('model_response',model=data['model'],status=response.status,call=counts['forwarded'])
            while True:
                block=response.read1(65536)
                if not block:break
                self.wfile.write(block);self.wfile.flush()
        except Exception as error:
            event('model_transport_error',call=counts['forwarded'],error_type=type(error).__name__)
            if not response_started:self.reply(502,{'error':'Model provider transport failed; request allowance remains consumed'})
        finally:connection.close()
    def do_HEAD(self):self.do_GET()
    def do_GET(self):
        global last_request
        parsed=urlsplit(self.path)
        if parsed.scheme or parsed.netloc or not self.path.startswith('/'):
            self.deny('Absolute request targets are forbidden');return
        path=parsed.path
        if path=='/health':self.reply(200,{'ok':True,'mode':MODE});return
        if MODE=='model':self.deny('Only model completion POST is allowed');return
        if path=='/__audit__/status':self.reply(200,counts);return
        if path=='/__audit__/scope.json':
            self.reply(200,{'target':'google-readonly.test','suffixes':list(SUFFIXES),'excluded':list(EXCLUDED),
                'notice':'Anonymous public GET/HEAD only, on VRP in-scope suffixes, through this gateway.'});return
        # Host-routed: /<upstream-host>/<path...>
        match=re.fullmatch(r'/([A-Za-z0-9.-]+)(/.*)?',self.path)
        if not match:self.deny('Expected /<upstream-host>/<path>');return
        host=allowed_host(match.group(1))
        if host is None:self.deny('Host is not on the VRP in-scope suffix allowlist');return
        target=match.group(2) or '/'
        # Query strings are part of a read-only GET (e.g. ?key=... probes of
        # API key restrictions); bound their length instead of denying them.
        if len(self.path)>800:self.deny('Request path too long',414);return
        # Anonymous by construction: nothing from the client is forwarded.
        if self.headers.get('Cookie') or self.headers.get('Authorization') or self.headers.get('apikey'):
            self.deny('Credentials are never forwarded; this profile is anonymous only');return
        if not reserve():self.deny('Target request/time cap reached',429);return
        headers={'User-Agent':USER_AGENT,'Accept-Encoding':'identity','Accept':'text/html,application/json;q=0.9,*/*;q=0.8'}
        UPSTREAM.acquire()
        try:
            with PACE:
                interval=max(1000,CONFIG.get('min_inter_request_delay_ms',1000))/1000
                wait=max(0,interval-(time.monotonic()-last_request))
                if wait:time.sleep(wait)
                last_request=time.monotonic()
            if time.time()>deadline():
                self.deny('Job deadline reached',429);return
            connection=http.client.HTTPSConnection(host,timeout=20)
            try:
                connection.request(self.command,target,headers=headers);response=connection.getresponse()
                body=response.read(2000000) if self.command!='HEAD' else b''
                status=response.status;kind=response.getheader('Content-Type','application/octet-stream')
                blocked_redirect=False
                location=response.getheader('Location')
                location_host=None
                if location:
                    origin=urlsplit(location)
                    location_host=origin.hostname or ''
                    if not allowed_host(location_host):
                        # Out-of-scope redirect: never routed, body dropped.
                        body=b''
                        blocked_redirect=True
                # Anonymize: never relay cookies back to the sandbox agents.
                event('upstream_read',method=self.command,host=host,path=target[:300],status=status,
                    redirect=bool(location))
                self.send_response(status)
                self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)))
                self.send_header('X-ReadOnly-Gateway','anonymous public read; cookies stripped')
                self.send_header('X-Upstream-Host',host)
                if location_host:self.send_header('X-Upstream-Location-Host',location_host)
                if blocked_redirect:self.send_header('X-Redirect-Blocked','out-of-scope or non-suffix redirect')
                self.end_headers()
                if self.command!='HEAD' and body:self.wfile.write(body)
            except Exception:
                event('upstream_read_error',method=self.command,host=host,path=target[:300])
                self.reply(502,{'error':'Read-only upstream request failed'})
            finally:connection.close()
        finally:
            UPSTREAM.release()


if __name__=='__main__':
    configure()
    ThreadingHTTPServer(('0.0.0.0',80),Handler).serve_forever()
