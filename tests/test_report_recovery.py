import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import jobs
from recover_report import assessment, digest, recover


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.job = jobs.create(Path(temp.name), 'local-lab', 'report-fixture')
        workspace = self.job.workspace
        (workspace / 'findings/evidence').mkdir(parents=True)
        (workspace / 'findings/evidence/proof.txt').write_text('synthetic control')
        (workspace / 'findings/high_01_fixture.md').write_text('synthetic committed finding')
        metadata = {'verification_status': 'verified', 'report_status': 'complete',
            'verified_evidence_hashes': {'findings/evidence/proof.txt': digest(b'synthetic control')}}
        draft = {'kind': 'finding', 'title': 'Fixture', 'severity': 'high', 'body': 'Synthetic only.', 'metadata': metadata}
        self.registry = {'materialized': True, 'artifacts': {'fixture': {
            'document_uuid': 'fixture', 'label': 'FIND-01', 'draft': draft, 'revisions': [
                {'revision': 2, 'author': {'role': 'finding_verifier'}, 'draft': draft},
                {'revision': 3, 'author': {'role': 'reporter'}, 'draft': draft,
                    'relative_path': 'findings/high_01_fixture.md',
                    'markdown_sha256': digest(b'synthetic committed finding')} ]}}}
        self.save()

    def save(self):
        jobs.atomic_json(self.job.workspace / 'plan/artifact-registry.json', self.registry)

    def test_recovery_is_idempotent_and_does_not_change_registry(self):
        before = (self.job.workspace / 'plan/artifact-registry.json').read_bytes()
        first = recover(self.job)
        self.assertEqual(recover(self.job), first)
        self.assertEqual(first['model_calls'], 0)
        self.assertEqual(first['target_requests'], 0)
        self.assertEqual(first['status'], 'report_only_complete')
        self.assertEqual((self.job.workspace / 'plan/artifact-registry.json').read_bytes(), before)

    def test_changed_evidence_or_canonical_document_fails(self):
        for relative in ['findings/evidence/proof.txt', 'findings/high_01_fixture.md']:
            path = self.job.workspace / relative
            original = path.read_bytes()
            path.write_text('changed')
            with self.assertRaises(ValueError): assessment(self.job.workspace)
            path.write_bytes(original)

    def test_missing_independent_verifier_fails(self):
        self.registry['artifacts']['fixture']['revisions'][0]['author']['role'] = 'exploit'
        self.save()
        with self.assertRaises(ValueError): assessment(self.job.workspace)

    def test_existing_report_is_not_overwritten(self):
        path = self.job.workspace / 'report/security-assessment-report.md'
        path.parent.mkdir()
        path.write_text('operator report')
        with self.assertRaises(ValueError): recover(self.job)
        self.assertEqual(path.read_text(), 'operator report')

    def test_evidence_symlink_is_rejected(self):
        path = self.job.workspace / 'findings/evidence/proof.txt'
        path.unlink()
        elsewhere = self.job.directory / 'outside.txt'
        elsewhere.write_text('synthetic control')
        path.symlink_to(elsewhere)
        with self.assertRaises(ValueError): assessment(self.job.workspace)
