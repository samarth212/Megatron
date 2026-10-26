#!/usr/bin/env python3
"""Exercise the configured provider without printing credentials."""
import json
import pathlib
import time
import urllib.request

import jobs

ROOT = pathlib.Path(__file__).resolve().parents[1]

def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--job')
    args = parser.parse_args()
    job = jobs.selected(ROOT, args.job)
    config = json.loads((ROOT / '.local/secrets/provider.json').read_text())
    messages = [{'role': 'user', 'content': 'Call lab_ping with value ready. This is a harmless integration test.'}]
    payload = {'model': config['model'], 'messages': messages, 'max_tokens': 256,
               'tools': [{'type': 'function', 'function': {'name': 'lab_ping', 'description': 'Return a readiness value', 'parameters': {'type': 'object', 'properties': {'value': {'type': 'string'}}, 'required': ['value']}}}],
               'tool_choice': {'type': 'function', 'function': {'name': 'lab_ping'}}}
    start = time.monotonic()
    def request(body):
        req = urllib.request.Request(config['base_url'].rstrip('/') + '/chat/completions', data=json.dumps(body).encode(), headers={'Authorization': 'Bearer '+config['api_key'], 'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=180) as response:
            return json.load(response)
    first = request(payload)
    msg = first['choices'][0]['message']
    calls = msg.get('tool_calls', [])
    assert calls and calls[0]['function']['name'] == 'lab_ping', 'Provider did not return a structured tool call'
    messages.extend([msg, {'role': 'tool', 'tool_call_id': calls[0]['id'], 'content': '{"ready":true}'}])
    second = request({'model':config['model'], 'messages': messages, 'max_tokens':256})
    assert second['choices'][0]['message'].get('content'), 'Missing completion after tool result'
    result = {'test':'structured_tool_roundtrip', 'passed':True, 'requested_model':config['model'], 'returned_model':first.get('model'), 'seconds':round(time.monotonic()-start,2), 'usage':[first.get('usage'),second.get('usage')]}
    target=job.evidence/'provider-check.json'; target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result))

if __name__ == '__main__':
    main()
