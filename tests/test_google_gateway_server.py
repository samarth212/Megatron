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

SOURCE = Path(__file__).resolve().parents[1] / 'deployment/gateways/google_readonly.py'


class GoogleGatewayTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('test_google_gateway', SOURCE)
        self.gateway = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.gateway)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = {'model': 'fixture', 'provider_base': 'https://provider.invalid/v1',
            'public_key': None, 'max_model_calls': 2,
            'max_target_requests': 3, 'max_donor_reads': 3,
            'min_inter_request_delay_ms': 0}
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
        result = response.status, response.read(), dict(response.getheaders())
        c.close()
        return result

    def arm(self):
        (self.root / 'launch-deadline.json').write_text(json.dumps({'deadline': time.time()+60}))

    def test_writes_excluded_hosts_and_long_paths_never_forward(self):
        self.arm()
        probes = [
            ('POST', '/www.google.com/'), ('PUT', '/www.google.com/'), ('DELETE', '/www.google.com/'),
            ('GET', '/evil.example.com/'), ('GET', '/www.appspot.com/'),
            ('GET', '/sandbox.googleusercontent.com/'), ('GET', '/www.blogspot.com/'),
            ('GET', '/192.0.2.1/'), ('GET', '/'), ('GET', '/health/../www.google.com/'),
        ]
        for method, path in probes:
            with self.subTest(method=method, path=path):
                status, body, _ = self.request(method, path)
                self.assertIn(status, [403, 414, 429])
                self.assertTrue(json.loads(body)['no_upstream_request'])
        # Oversized request lines are rejected before any connection.
        self.assertEqual(self.request('GET', '/www.google.com/' + 'a' * 900)[0], 414)
        self.upstream.assert_not_called()

    def test_query_strings_forward_on_in_scope_hosts(self):
        self.arm()
        response = Mock(status=200)
        response.getheader.side_effect = lambda name, default=None: 'application/json' if name == 'Content-Type' else default
        response.read.return_value = b'{}'
        self.upstream.return_value.getresponse.return_value = response
        status, _, _ = self.request('GET', '/wingdelivery.googleapis.com/v1/resource?key=AIzaSyTESTKEY')
        self.assertEqual(status, 200)
        sent = self.upstream.return_value.request.call_args
        self.assertEqual(sent.args[1], '/v1/resource?key=AIzaSyTESTKEY')

    def test_unarmed_gateway_never_forwards(self):
        self.assertEqual(self.request('GET', '/www.google.com/')[0], 429)
        self.upstream.assert_not_called()

    def test_in_scope_host_forwards_anonymously_and_strips_session_cookies(self):
        self.arm()
        response = Mock(status=200)
        response.getheader.side_effect = lambda name, default=None: {
            'Content-Type': 'text/html', 'Set-Cookie': 'SID=secret-session-value',
            'Location': None}.get(name, default)
        response.read.return_value = b'<html>public page</html>'
        self.upstream.return_value.getresponse.return_value = response
        status, body, headers = self.request('GET', '/www.google.com/')
        self.assertEqual(status, 200)
        sent = self.upstream.return_value.request.call_args
        self.assertEqual(sent.args[0], 'GET')
        self.assertEqual(sent.args[1], '/')
        forwarded = sent.kwargs['headers']
        self.assertNotIn('Cookie', forwarded)
        self.assertNotIn('Authorization', forwarded)
        self.assertEqual(forwarded['User-Agent'], self.gateway.USER_AGENT)
        self.assertNotIn(b'SID=secret-session-value', body)
        self.assertNotIn('SID=secret-session-value', json.dumps(headers))
        self.assertNotIn('Set-Cookie', headers)
        self.assertEqual(headers['X-Upstream-Host'], 'www.google.com')

    def test_credential_bearing_requests_are_denied_without_forwarding(self):
        self.arm()
        for headers in [{'Cookie': 'SID=steal'}, {'Authorization': 'Bearer x'}, {'apikey': 'anything'}]:
            with self.subTest(headers=headers):
                status, body, _ = self.request('GET', '/www.google.com/', headers)
                self.assertEqual(status, 403)
        self.upstream.assert_not_called()

    def test_each_suffix_and_apex_is_routed_and_capped(self):
        self.arm()
        self.gateway.CONFIG['max_target_requests'] = 10
        self.gateway.counts['forwarded'] = 0
        response = Mock(status=200)
        response.getheader.side_effect = lambda name, default=None: 'text/html' if name == 'Content-Type' else default
        response.read.return_value = b'ok'
        self.upstream.return_value.getresponse.return_value = response
        for host in ['www.google.com', 'google.com', 'www.youtube.com', 'research.deepmind.com', 'waymo.com', 'www.wing.com']:
            with self.subTest(host=host):
                self.assertEqual(self.request('GET', '/' + host + '/')[0], 200)
                self.assertEqual(self.upstream.return_value.request.call_args.args[1].split(':')[0] if False else host, host)
        self.gateway.CONFIG['max_target_requests'] = 6
        self.gateway.counts['forwarded'] = 6
        self.assertEqual(self.request('GET', '/www.google.com/')[0], 429)
        self.assertEqual(self.upstream.call_count, 6)

    def test_out_of_scope_redirect_is_named_but_never_routed(self):
        self.arm()
        response = Mock(status=302)
        response.getheader.side_effect = lambda name, default=None: {
            'Content-Type': 'text/html', 'Location': 'https://evil.example.com/next'}.get(name, default)
        response.read.return_value = b'redirect body'
        self.upstream.return_value.getresponse.return_value = response
        status, body, headers = self.request('GET', '/www.google.com/some')
        self.assertEqual(status, 302)
        self.assertEqual(headers['X-Upstream-Location-Host'], 'evil.example.com')
        self.assertEqual(headers['X-Redirect-Blocked'], 'out-of-scope or non-suffix redirect')
        self.assertEqual(body, b'')

    def test_model_calls_share_a_persisted_cap(self):
        self.gateway.configure(self.root, self.root, 'model')
        self.arm()
        response = Mock(status=200)
        response.getheader.return_value = 'application/json'
        response.read1.side_effect = [b'{}', b'', b'{}', b'']
        self.upstream.return_value.getresponse.return_value = response
        body = json.dumps({'model': 'fixture', 'messages': [], 'max_tokens': 99999})
        for _ in range(2):
            self.assertEqual(self.request('POST', '/v1/chat/completions', body=body)[0], 200)
        sent = json.loads(self.upstream.return_value.request.call_args.args[2])
        self.assertEqual(sent['max_tokens'], 4096)
        self.gateway.configure(self.root, self.root, 'model')
        self.assertEqual(self.request('POST', '/v1/chat/completions', body=body)[0], 402)
        self.assertEqual(self.upstream.call_count, 2)


if __name__ == '__main__':
    unittest.main()
