"""Live-run gateways: allowlisted read-only target requests, bounded GLM calls."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit,parse_qsl,urlencode

LOCK=threading.Lock();PACE=threading.Lock();last_request=0
UPSTREAM=threading.Semaphore(1)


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


def reserve(*,donor=False):
    with LOCK:
        maximum=CONFIG['max_model_calls'] if MODE=='model' else CONFIG['max_target_requests']
        if time.time()>deadline() or counts['forwarded']>=maximum or (donor and counts['donor_reads']>=CONFIG['max_donor_reads']):
            counts['blocked']+=1;counter_file.write_text(json.dumps(counts));return False
        counts['forwarded']+=1
        if donor:counts['donor_reads']+=1
        counter_file.write_text(json.dumps(counts));return True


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
        event('blocked',method=self.command,path=urlsplit(self.path).path,reason=message)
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
        if path=='/__audit__/public-config.json':
            self.reply(200,{'api_base':'http://seedmoney-readonly.test/_backend','public_api_key':CONFIG['public_key'],
                'notice':'Public key copied from the deployed browser bundle; not a privileged credential. All upstream reads are live; donor values are redacted.'});return
        if path=='/__audit__/status':self.reply(200,counts);return
        host='challenge.seedmoney.org';target=self.path;donor=False
        if path.startswith('/_backend/'):
            host='api.seedmoney.org';resource=path.removeprefix('/_backend')
            allowed={'/rest/v1/users':{'id'},'/rest/v1/campaigns':{'campaign_id','name','status','givebutterlink'},
                '/rest/v1/transactions':{'transaction_id','email','phone','first_name','last_name'},
                '/rest/v1/leaderboard_transactions':{'campaign_id','date','transacted_at','amount_donated','status'}}
            if resource not in allowed:self.deny('Backend endpoint not allowlisted');return
            query=dict(parse_qsl(urlsplit(self.path).query,keep_blank_values=True))
            if set(query)-{'select','limit','order','email','status'}:self.deny('Backend query not allowlisted');return
            selected=set(query.get('select','').split(','))
            if not selected or not selected<=allowed[resource]:self.deny('Backend columns not allowlisted');return
            if 'email' in query and query['email'] not in ['like.*@*','not.is.null']:self.deny('Only presence filtering is permitted');return
            if 'status' in query and query['status']!='eq.published':self.deny('Only published campaign filter is permitted');return
            query['limit']='1'
            if resource.endswith('/transactions'):
                query['order']='transaction_id.asc'
                query['email']='like.*@*'
                public_credential=(self.headers.get('apikey')==CONFIG['public_key']
                    or self.headers.get('Authorization')=='Bearer '+CONFIG['public_key'])
                donor=self.command=='GET' and public_credential and bool(selected & {'email','phone','first_name','last_name'})
            elif 'order' in query:self.deny('Ordering is not allowlisted for this endpoint');return
            target=resource+'?'+urlencode(query)
        elif path not in ['/','/dashboard','/dashboard/users'] and not re.fullmatch(r'/_next/static/chunks/[A-Za-z0-9_.-]+\.(js|css)',path):
            self.deny('Endpoint may write or is outside the read-only allowlist');return
        elif urlsplit(self.path).query:self.deny('Application query parameters not allowlisted');return
        if not reserve(donor=donor):self.deny('Target request/time cap reached',429);return
        headers={'User-Agent':'SeedMoney-owner-authorized-Megatron-readonly-test','Accept-Encoding':'identity'}
        key=self.headers.get('apikey')
        if key:
            if key!=CONFIG['public_key']:self.deny('Only the deployed public browser key is permitted');return
            headers['apikey']=key
        authorization=self.headers.get('Authorization')
        if authorization:
            if authorization!='Bearer '+CONFIG['public_key']:self.deny('User or privileged credentials forbidden');return
            headers['Authorization']=authorization
        UPSTREAM.acquire()
        with PACE:
            interval=max(1000,CONFIG.get('min_inter_request_delay_ms',1000))/1000
            wait=max(0,interval-(time.monotonic()-last_request))
            if wait:time.sleep(wait)
            last_request=time.monotonic()
        if time.time()>deadline():
            UPSTREAM.release();self.deny('Job deadline reached',429);return
        connection=http.client.HTTPSConnection(host,timeout=20)
        try:
            connection.request(self.command,target,headers=headers);response=connection.getresponse()
            body=response.read(2000000) if self.command!='HEAD' else b''
            status=response.status;kind=response.getheader('Content-Type','application/octet-stream')
            content_range=response.getheader('Content-Range');redacted_fields={}
            if host=='api.seedmoney.org' and status==200 and body:
                data=json.loads(body)
                if not isinstance(data,list) or len(data)>1:raise ValueError('Unexpected backend response')
                for row in data:
                    if (not isinstance(row,dict) or not set(row)<=selected
                            or any(isinstance(value,(list,dict)) for value in row.values())):
                        raise ValueError('Unexpected backend row or columns')
                    for name in ['email','phone','first_name','last_name']:
                        if name in row:
                            value=row[name];present=value is not None and value!='';redacted_fields[name]=present
                            row[name]='[REDACTED_NONEMPTY_'+name.upper()+']' if present else value
                body=json.dumps(data).encode()
            elif host=='api.seedmoney.org' and body:
                body=json.dumps({'error':'Upstream read rejected','status':status}).encode()
            elif host=='challenge.seedmoney.org':
                body=body.replace(b'https://api.seedmoney.org',b'http://seedmoney-readonly.test/_backend')
            event('upstream_read',method=self.command,host=host,path=target,status=status,redacted_field_presence=redacted_fields)
            self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)))
            self.send_header('X-ReadOnly-Gateway','live-upstream; personal values redacted')
            self.send_header('X-Upstream-Host',host)
            if content_range:self.send_header('Content-Range',content_range)
            location=response.getheader('Location')
            if location and (location.startswith('/') or urlsplit(location).hostname=='challenge.seedmoney.org'):
                self.send_header('Location',urlsplit(location).path or '/')
            self.end_headers()
            if self.command!='HEAD':self.wfile.write(body)
        except Exception:
            event('upstream_read_error',method=self.command,host=host,path=target)
            self.reply(502,{'error':'Read-only upstream request failed'})
        finally:
            connection.close();UPSTREAM.release()

if __name__=='__main__':
    configure()
    ThreadingHTTPServer(('0.0.0.0',80),Handler).serve_forever()
