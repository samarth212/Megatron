"""Synthetic launch policy shared by offline admission tests."""
import datetime as dt
import json

import jobs


def provision(root):
    now = dt.datetime.now(dt.timezone.utc).date()
    program = {'kind':'vdp','authorization':'Synthetic offline test owner',
        'targets':['seedmoney-readonly.test'],'out_of_scope':['challenge.seedmoney.org','api.seedmoney.org'],
        'osint_egress_hosts':[], 'credentials':{},
        'window':{'start':str(now),'end':str(now+dt.timedelta(days=1))},
        'rate_limits':{'max_concurrent_connections':1,'min_inter_request_delay_ms':1000}}
    profile = {'gateway':'seedmoney-readonly','model':'fixture-glm',
        'provider_file':'.local/secrets/provider.json','public_key':'sb_publishable_synthetic',
        'limits':{'max_model_calls':50,'max_target_requests':80,'max_donor_reads':3,
            'max_seconds':900,'stall_seconds':240,'poll_seconds':10}}
    jobs.atomic_json(root/'programs/fixture/program.json',program)
    (root/'programs/fixture/scope.md').write_text('Synthetic fixture. No target access.')
    jobs.atomic_json(root/'.local/launch-profiles/fixture.json',profile)
    jobs.atomic_json(root/'.local/secrets/provider.json',{
        'base_url':'https://provider.invalid/v1','api_key':'synthetic-secret-key','model':'default-model'})
    return program, profile
