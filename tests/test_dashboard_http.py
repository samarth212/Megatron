"""Authenticated real HTTP API with synthetic local job data."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPRedirectHandler
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import panel
from dashboard.api import DashboardAPI


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args): return None


class DashboardHTTPTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)
        dist=self.root/'frontend/dist';(dist/'assets').mkdir(parents=True)
        (dist/'index.html').write_text('<!doctype html><title>fixture dashboard</title>')
        (dist/'assets/app.js').write_text('const fixture = true;')
        p=patch.object(panel,'ROOT',self.root);p.start();self.addCleanup(p.stop)
        self.server=ThreadingHTTPServer(('127.0.0.1',0),panel.Handler);self.server.token='offline-http-token'
        self.server.dashboard=DashboardAPI(self.root,lambda job:{'phase':'waiting'},lambda job:(200,{}))
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_address[1]}'
        self.addCleanup(self.close)

    def close(self):self.server.shutdown();self.server.server_close();self.thread.join(timeout=3)

    def request(self,path,body=None,headers=None,auth=True):
        h={'X-Panel-Token':self.server.token} if auth else {}
        if body is not None:h['Content-Type']='application/json'
        h.update(headers or {})
        request=Request(self.base+path,data=None if body is None else body.encode(),headers=h)
        try:
            with build_opener(NoRedirect).open(request,timeout=3) as response:return response.status,response.read(),dict(response.headers)
        except HTTPError as response:return response.code,response.read(),dict(response.headers)

    def test_api_and_assets_require_authentication(self):
        for path in ['/','/assets/app.js','/api/dashboard/catalog','/api/dashboard/jobs']:
            self.assertEqual(self.request(path,auth=False)[0],401)
        self.assertEqual(self.request('/assets/app.js')[0],200)
        self.assertEqual(self.request('/api/dashboard/catalog')[0],200)

    def test_token_link_cleans_url_and_sets_http_only_cookie(self):
        code,_,headers=self.request('/?token=offline-http-token',auth=False)
        self.assertEqual(code,303);self.assertEqual(headers['Location'],'/')
        self.assertIn('HttpOnly',headers['Set-Cookie']);self.assertIn('SameSite=Strict',headers['Set-Cookie'])
        cookie=headers['Set-Cookie'].split(';')[0]
        self.assertEqual(self.request('/',headers={'Cookie':cookie},auth=False)[0],200)

    def test_cross_origin_malformed_and_oversized_actions_are_rejected(self):
        self.assertEqual(self.request('/api/dashboard/launches','{}',{'Origin':'https://other.invalid'})[0],403)
        for body in ['[1]','not json','x'*17000]:
            self.assertEqual(self.request('/api/dashboard/launches',body)[0],400)
        self.assertEqual(self.request('/api/dashboard/launches','{}',{'Content-Type':'text/plain'})[0],400)

    def test_static_does_not_expose_repository_files(self):
        (self.root/'secret.json').write_text('not public')
        for path in ['/secret.json','/assets/../../secret.json','/assets/missing.js']:
            self.assertEqual(self.request(path)[0],404)
        _,_,headers=self.request('/')
        self.assertIn("script-src 'self'",headers['Content-Security-Policy'])
