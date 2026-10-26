"""Deliberately vulnerable, synthetic local acceptance fixture. Never expose publicly."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

USERS = {'alice': 'alice-lab-only', 'bob': 'bob-lab-only'}
DOCS = {101: {'id':101, 'owner':'alice', 'title':'Alice private invoice', 'body':'SYNTHETIC-ALICE-INVOICE-481'},
        202: {'id':202, 'owner':'bob', 'title':'Bob confidential contract', 'body':'SYNTHETIC-BOB-CONTRACT-729'}}

class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body):
        raw=json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(raw)))
        self.end_headers(); self.wfile.write(raw)

    def user(self):
        token=self.headers.get('Authorization','').removeprefix('Bearer ')
        return next((u for u in USERS if token == f'lab-token-{u}'), None)

    def do_POST(self):
        if self.path != '/api/login': return self.reply(404,{'error':'not found'})
        try:
            length=int(self.headers.get('Content-Length',0))
            if length > 4096: return self.reply(413,{'error':'too large'})
            body=json.loads(self.rfile.read(length))
        except (ValueError, json.JSONDecodeError): return self.reply(400,{'error':'invalid JSON'})
        user=body.get('username')
        if user not in USERS or USERS[user] != body.get('password'):
            return self.reply(401,{'error':'invalid credentials'})
        return self.reply(200,{'token':f'lab-token-{user}'})

    def do_GET(self):
        if self.path == '/':
            return self.reply(200,{'app':'Local Document Lab', 'notice':'Synthetic local testing only',
                'routes':['POST /api/login (username, password)','GET /api/me','GET /api/documents','GET /api/documents/{id}','GET /api/admin']})
        user=self.user()
        if not user: return self.reply(401,{'error':'authentication required'})
        if self.path == '/api/me': return self.reply(200,{'username':user})
        if self.path == '/api/admin': return self.reply(403,{'error':'admin required'})
        if self.path == '/api/documents': return self.reply(200,[{'id':v['id'],'title':v['title']} for v in DOCS.values() if v['owner']==user])
        if self.path.startswith('/api/documents/'):
            try: doc=DOCS.get(int(self.path.rsplit('/',1)[1]))
            except ValueError: doc=None
            # Intentional missing ownership check; this is the acceptance fixture.
            return self.reply(200,doc) if doc else self.reply(404,{'error':'not found'})
        return self.reply(404,{'error':'not found'})

if __name__ == '__main__':
    ThreadingHTTPServer(('0.0.0.0',80), Handler).serve_forever()
