"""Real tools: missing proof cannot become verified; skipped work cannot complete."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import yaml
from langchain_core.messages import AIMessage, ToolMessage

import test_fixed_handoff as fixture
from decepticon.artifacts import ActorContext, ArtifactError, ArtifactRegistry
from decepticon.middleware.search_evidence import SpecialistHandoff, import_specialist_edits
from decepticon.middleware.search_policy import SearchSession
from decepticon.middleware.search_runtime import SearchRuntimeMiddleware
from decepticon.tools.opplan import _scoped_opplan_backend, build_opplan_tools


class CoordinationTests(unittest.TestCase):
    setUp = fixture.FixedHandoffTests.setUp
    handoff = fixture.FixedHandoffTests.handoff

    def verifier_result(self, pointer=None):
        path = self.workspace / self.candidate.current_path
        parts = path.read_text().split('---', 2)
        metadata = yaml.safe_load(parts[1])
        metadata.update(verification_status='verified', verification_rationale='Scripted fixture only.')
        if pointer is not None:
            metadata['evidence_pointer'] = pointer
        header = '\n'.join(f'{json.dumps(k)}: {json.dumps(v)}' for k, v in metadata.items())
        path.write_text('---\n' + header + '\n---\n\n' + parts[2])
        registry = ArtifactRegistry.model_validate_json(self.state['artifact_registry'])
        return import_specialist_edits(registry, _scoped_opplan_backend(self.backend, '/workspace'),
            SpecialistHandoff(context=ActorContext(actor='fixture:verifier', role='finding_verifier'),
                assignment=str(self.candidate.document_uuid), scope_digest='a'*64))

    def test_verified_without_explicit_proof_is_rejected(self):
        with self.assertRaisesRegex(ArtifactError, 'Verified verdict requires evidence_pointer'):
            self.verifier_result()
        before = ArtifactRegistry.model_validate_json(self.state['artifact_registry'])
        self.assertEqual(before.artifacts[str(self.candidate.document_uuid)].draft.metadata['verification_status'], 'unverified')

    def test_empty_and_missing_proof_are_rejected(self):
        (self.workspace/'findings/evidence').mkdir()
        (self.workspace/'findings/evidence/empty.txt').touch()
        for name in ['empty.txt','missing.txt']:
            with self.subTest(name=name), self.assertRaises(ArtifactError):
                self.verifier_result('findings/evidence/'+name)

    def test_invalid_path_is_a_recoverable_contract_error(self):
        with self.assertRaisesRegex(ArtifactError, 'engagement-relative'):
            self.verifier_result('/workspace/findings/evidence/not-relative.txt')

    def test_explicit_saved_proof_gets_native_hashes(self):
        (self.workspace/'findings/evidence').mkdir()
        (self.workspace/'findings/evidence/proof.json').write_text('{"test_fixture":true}')
        result = self.verifier_result('findings/evidence/proof.json')
        finding = result.artifacts[str(self.candidate.document_uuid)]
        self.assertEqual(finding.revisions[-1].author.role, 'finding_verifier')
        hashes = finding.draft.metadata['verified_evidence_hashes']
        self.assertEqual(list(hashes), ['findings/evidence/proof.json'])
        self.assertEqual(len(next(iter(hashes.values()))), 64)

    def test_bad_verifier_metadata_restores_unverified_document_without_erasing_proof(self):
        with self.assertRaises(ArtifactError):
            self.verifier_result()
        proof=self.workspace/'findings/evidence/independent.txt'
        proof.parent.mkdir()
        proof.write_text('Synthetic independent result remains available for metadata repair.')
        state={**self.state,'search_state':SearchSession(thread_id='fixture-thread',run_id='fixture-run',
            started_at='2026-10-28T00:00:00+00:00').model_dump_json()}
        request=SimpleNamespace(state=state,tool_call={'name':'task','id':'bad-metadata',
            'args':{'task_id':'fixture-objective','subagent_type':'finding_verifier',
                    'description':str(self.candidate.document_uuid)}})
        with patch('decepticon.middleware.search_runtime.get_config',return_value={'configurable':{}}):
            result=SearchRuntimeMiddleware(self.backend)._returned(request,
                ToolMessage(content='Synthetic verifier returned.',tool_call_id='bad-metadata'))
        self.assertEqual(result.update['messages'][-1].status,'error')
        registry=ArtifactRegistry.model_validate_json(result.update['artifact_registry'])
        self.assertEqual(registry.artifacts[str(self.candidate.document_uuid)].draft.metadata['verification_status'],'unverified')
        self.assertIn('unverified',(self.workspace/self.candidate.current_path).read_text())
        self.assertTrue(proof.is_file())

    def test_pending_cannot_complete_without_a_successful_worker_return(self):
        self.handoff()
        objective = next(row for row in self.state['objectives'] if row['workflow_stage']=='verify')
        tool = next(tool for tool in build_opplan_tools(self.backend) if tool.name=='update_objective')
        def complete():
            return tool.func(objective_id=objective['id'], state=self.state, status='completed',
                outcome='objective-met', tool_call_id='complete-fixture')
        result = complete()
        self.assertEqual(result.update['messages'][0].status,'error')
        self.state['messages'] += [AIMessage(content='', tool_calls=[{
            'name':'task','id':'failed-worker','args':{'task_id':objective['id']},'type':'tool_call'}]),
            ToolMessage(content='Rejected', status='error', tool_call_id='failed-worker')]
        self.assertEqual(complete().update['messages'][0].status,'error')
        self.assertEqual(objective['status'],'pending')
