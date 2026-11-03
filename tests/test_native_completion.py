"""Synthetic snapshots test receipt binding, never vulnerability truth."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from native_completion import native_completion


def fixture(job, handles, *, disposition='goal_met'):
    def artifact(relative, kind, content, metadata=None, links=None):
        path=job.workspace/relative;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(content)
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        draft={'kind':kind,'metadata':metadata or {},'links':links or []}
        return {'draft':draft,'revisions':[{'revision':1,'draft':draft,'relative_path':relative,
            'markdown_sha256':digest,'content_hash':digest}]}
    finding=artifact('findings/FIND-001.md','finding','Synthetic offline fixture.',{'verification_status':'verified'})
    link={'document_uuid':'finding','revision':1,'content_hash':finding['revisions'][0]['content_hash']}
    report=artifact('report/draft.md','assessment_report','Synthetic report.',links=[link])
    plan=job.workspace/'plan';plan.mkdir(parents=True,exist_ok=True)
    (plan/'artifact-registry.json').write_text(json.dumps({'materialized':True,'artifacts':{'finding':finding,'report':report}}))
    receipt={'schema_version':2,'thread_id':handles.thread_id,'run_id':'native-search',
        'plan_revision':4,'disposition':disposition,'report_document_uuid':'report','report_revision':1,
        'report_sha256':report['revisions'][0]['markdown_sha256'],
        'goal_finding_uuids':['finding'] if disposition=='goal_met' else []}
    return {'search_receipt':json.dumps(receipt),'search_state':json.dumps({'run_id':'native-search',
        'status':'terminal','disposition':disposition,'reviewed_plan_revision':4}),'plan_revision':4}


class NativeCompletionTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        root=Path(temporary.name)
        self.job=SimpleNamespace(root=root,workspace=root/'workspace')
        self.handles=SimpleNamespace(thread_id='this-thread')
        self.response=fixture(self.job,self.handles)

    def test_matching_receipt_returns_only_pinned_paths(self):
        done=native_completion(self.job,self.handles,self.response)
        self.assertEqual(done['disposition'],'goal_met')
        self.assertEqual(done['verified'],['workspace/findings/FIND-001.md'])

    def test_files_alone_do_not_complete(self):
        self.assertIsNone(native_completion(self.job,self.handles,{}))

    def test_changed_report_or_finding_cannot_complete(self):
        for relative in ['report/draft.md','findings/FIND-001.md']:
            response=fixture(self.job,self.handles)
            (self.job.workspace/relative).write_text('changed after receipt')
            self.assertIsNone(native_completion(self.job,self.handles,response))

    def test_foreign_thread_and_stale_revision_do_not_complete(self):
        for key,value in [('thread_id','other-thread'),('plan_revision',3),('report_revision',2)]:
            receipt=json.loads(self.response['search_receipt']);receipt[key]=value
            response={**self.response,'search_receipt':json.dumps(receipt)}
            self.assertIsNone(native_completion(self.job,self.handles,response))

    def test_scope_complete_does_not_claim_verified_finding(self):
        done=native_completion(self.job,self.handles,fixture(self.job,self.handles,disposition='scope_complete'))
        self.assertEqual(done['verified'],[])
        self.assertEqual(done['disposition'],'scope_complete')
