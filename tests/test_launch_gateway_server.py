"""Real local HTTP listener; upstream transport is always synthetic."""
import http.client
from http.server import ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock

SOURCE = Path(__file__).resolve().parents[1] / 'deployment/gateways/seedmoney_readonly.py'


class GatewayTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('test_gateway', SOURCE)
        self.gateway = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.gateway)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = {'model': 'fixture', 'provider_base': 'https://provider.invalid/v1',
            'public_key': 'synthetic-public-key', 'max_model_calls': 2,
            'max_target_requests': 3, 'max_donor_reads': 1}
        (self.root / 'config.json').write_text(json.dumps(self.config))
        self.gateway.configure(self.root, self.root, 'target')
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.gateway.Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.transport = patch.object(self.gateway.http.client, 'HTTPSConnection')
        self.upstream = self.transport.start()
        self.addCleanup(self.transport.stop)

    def request(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        c.request(method, path, body=body, headers=headers or {})
        response = c.getresponse()
        result = response.status, response.read()
        c.close()
        return result

    def arm(self):
        (self.root / 'launch-deadline.json').write_text(json.dumps({'deadline': time.time()+60}))

    def test_unarmed_writes_and_forbidden_routes_never_forward(self):
        for method, path in [('GET','/'),('POST','/'),('DELETE','/'),('GET','/api/publish-campaigns'),('GET','/_backend/rest/v1/secrets?select=id')]:
            status, body = self.request(method, path)
            self.assertIn(status, [403,429])
            self.assertTrue(json.loads(body)['no_upstream_request'])
        self.upstream.assert_not_called()

    def test_donor_redaction_and_shared_read_cap(self):
        self.arm()
        response = Mock(status=200)
        response.getheader.side_effect = lambda name, default=None: 'application/json' if name=='Content-Type' else default
        response.read.return_value = b'[{"email":"private@example.invalid","phone":"555123","first_name":"private","last_name":"person"}]'
        self.upstream.return_value.getresponse.return_value = response
        path = '/_backend/rest/v1/transactions?select=email,phone,first_name,last_name&limit=100'
        status, body = self.request('GET', path, {'apikey':self.config['public_key']})
        self.assertEqual(status, 200)
        self.assertNotIn(b'private', body)
        self.assertIn(b'REDACTED_NONEMPTY_EMAIL', body)
        self.assertIn('limit=1', self.upstream.return_value.request.call_args.args[1])
        self.assertEqual(self.request('GET', path, {'apikey':self.config['public_key']})[0], 429)
        self.assertEqual(self.upstream.call_count, 1)
        self.gateway.configure(self.root,self.root,'target')
        self.assertEqual(self.gateway.counts['donor_reads'], 1)

    def test_expired_deadline_never_forwards(self):
        (self.root / 'launch-deadline.json').write_text('{"deadline":1}')
        self.assertEqual(self.request('GET','/')[0],429)
        self.upstream.assert_not_called()

    def test_stop_marker_revokes_an_unexpired_job(self):
        self.arm()
        (self.root/'stop.json').write_text('{"revoked":true}')
        self.assertEqual(self.request('GET','/')[0],429)
        self.upstream.assert_not_called()

    def test_model_calls_share_a_persisted_cap_and_tokens_are_clamped(self):
        self.gateway.configure(self.root,self.root,'model')
        self.arm()
        response = Mock(status=200)
        response.getheader.return_value = 'application/json'
        response.read1.side_effect = [b'{}', b'', b'{}', b'']
        self.upstream.return_value.getresponse.return_value = response
        body = json.dumps({'model':'fixture','messages':[], 'max_tokens':99999})
        for _ in range(2):
            self.assertEqual(self.request('POST','/v1/chat/completions',body=body)[0],200)
        sent = json.loads(self.upstream.return_value.request.call_args.args[2])
        self.assertEqual(sent['max_tokens'],4096)
        self.gateway.configure(self.root,self.root,'model')
        self.assertEqual(self.request('POST','/v1/chat/completions',body=body)[0],402)
        self.assertEqual(self.upstream.call_count,2)

    def response(self, body):
        response=Mock(status=200)
        response.getheader.side_effect=lambda name,default=None: 'application/json' if name=='Content-Type' else default
        response.read.return_value=body
        self.upstream.return_value.getresponse.return_value=response

    def test_bearer_only_donor_requests_cannot_bypass_read_cap(self):
        self.arm();self.response(b'[{"email":"private@example.invalid"}]')
        path='/_backend/rest/v1/transactions?select=email'
        headers={'Authorization':'Bearer '+self.config['public_key']}
        self.assertEqual(self.request('GET',path,headers)[0],200)
        self.assertEqual(self.request('GET',path,headers)[0],429)
        self.assertEqual(self.upstream.call_count,1)

    def test_configured_slower_pacing_is_honored(self):
        self.arm();self.response(b'[]')
        self.gateway.CONFIG['min_inter_request_delay_ms']=5000
        self.gateway.last_request=99
        with patch.object(self.gateway.time,'monotonic',return_value=100),patch.object(self.gateway.time,'sleep') as sleep:
            self.assertEqual(self.request('GET','/_backend/rest/v1/users?select=id')[0],200)
        sleep.assert_called_once_with(4)

    def test_unexpected_backend_fields_or_rows_are_never_returned(self):
        self.arm()
        for body in [b'[{"id":"fixture","unexpected":"private-value"}]',b'["private-value"]']:
            with self.subTest(body=body):
                self.response(body)
                status,returned=self.request('GET','/_backend/rest/v1/users?select=id')
                self.assertEqual(status,502)
                self.assertNotIn(b'private-value',returned)

    def test_absolute_request_target_never_forwards(self):
        self.arm();self.response(b'[]')
        self.assertEqual(self.request('GET','https://unapproved.invalid/')[0],403)
        self.upstream.assert_not_called()

    def test_malformed_model_requests_are_rejected_without_provider_calls(self):
        self.gateway.configure(self.root,self.root,'model');self.arm()
        for value in [[], {'model':'fixture','max_tokens':-1}, {'model':'fixture','max_tokens':'many'}, {'model':'fixture','n':2}]:
            with self.subTest(value=value):
                self.assertEqual(self.request('POST','/v1/chat/completions',body=json.dumps(value))[0],400)
        self.assertEqual(self.request('POST','/v1/chat/completions',headers={'Content-Length':'invalid'},body='{}')[0],400)
        self.upstream.assert_not_called()

    def test_model_transport_failure_is_explicit_and_does_not_reset_budget(self):
        self.gateway.configure(self.root,self.root,'model');self.arm()
        self.upstream.return_value.request.side_effect=TimeoutError('synthetic transport outage')
        status,body=self.request('POST','/v1/chat/completions',body=json.dumps({'model':'fixture'}))
        self.assertEqual(status,502)
        self.assertIn('allowance remains consumed',json.loads(body)['error'])
        self.assertEqual(self.gateway.counts['forwarded'],1)
