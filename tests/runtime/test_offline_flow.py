"""Scripted evidence-to-report plumbing. This does not test agent reasoning.

Run only in the runtime image with --network none; no credentials are mounted.
Sandbox responses and reports are fixtures, never vulnerability claims.
"""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from decepticon.tools.verification import validate_workspace_finding
from decepticon.tools.reporting.finding_quality import check_finding_content
from decepticon.tools.reporting.evidence_contract import validate_finding_document

VECTOR = 'CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H'


class ScriptedSandbox:
    def __init__(self, job, *, baseline_matches=False, footer='[DCPTN_COMPLETE exit=0]'):
        self.job, self.baseline_matches, self.footer = job, baseline_matches, footer
        self.calls = []

    async def execute_tmux_async(self, *, command, **kwargs):
        self.calls.append(command)
        await asyncio.sleep(.01)
        if command == self.job + '-positive':
            return f'{self.job}-proof\n{self.footer}'
        if command == self.job + '-negative':
            value = self.job + ('-proof' if self.baseline_matches else '-baseline')
            return f'{value}\n[DCPTN_COMPLETE exit=0]'
        raise AssertionError('command belongs to a different job')


def verify(job, sandbox, negative=True):
    with patch('decepticon.tools.verification.get_sandbox', return_value=sandbox):
        raw = asyncio.run(validate_workspace_finding.ainvoke({
            'finding_id':'FIND-001', 'poc_command':job+'-positive',
            'success_patterns':job+'-proof',
            'negative_command':job+'-negative' if negative else '',
            'negative_patterns':job+'-baseline', 'cvss_vector':VECTOR,
        }))
    return json.loads(raw)


def worker(root, job):
    workspace = root/job
    evidence = workspace/'findings/evidence/verification.json'
    evidence.parent.mkdir(parents=True)
    sandbox = ScriptedSandbox(job)
    result = verify(job, sandbox)
    assert result['validated'] is True
    assert sandbox.calls == [job+'-positive',job+'-negative']
    evidence.write_text(json.dumps({'test_fixture':True,'job':job,'result':result},indent=2))
    content = f'''---
id: FIND-001
test_fixture: true
result_kind: vulnerability
severity: high
verification_status: verified
verification_rationale: Scripted positive and baseline differ; no real vulnerability claim.
report_status: draft
evidence_pointer: findings/evidence/verification.json
cvss_vector: {VECTOR}
cvss_score: 9.8
cvss_version: "3.1"
---
## Summary
Synthetic plumbing fixture for {job}.
## Verification
Scripted responses only. Not an agent investigation or real exploit.
## Impact
No demonstrated real-world impact. The score is fixture data.
## Remediation
No production remediation is inferred from this test.
'''
    finding = workspace/'findings/FIND-001.md'
    finding.write_text(content)
    assert not check_finding_content('findings/FIND-001.md',content,evidence_exists=lambda p: (workspace/p).is_file())
    assert validate_finding_document(workspace,'findings/FIND-001.md').valid
    reports = workspace/'report'; reports.mkdir()
    (reports/'security-assessment-report.md').write_text(f'# Scripted test fixture: {job}\n\nNo real vulnerability or agent reasoning was tested.\n\nEvidence: ../findings/evidence/verification.json\n')
    # Exercise the real supervisor completion function in this worker process.
    sys.path.insert(0,'/repo/scripts')
    import supervise
    supervise.ROOT = root
    supervise.WORKSPACE = workspace
    completed = supervise.completion()
    assert completed == {'reports':[job+'/report/security-assessment-report.md'], 'verified':[job+'/findings/FIND-001.md']}, completed
    print(json.dumps({'job':job,'test_fixture':True,'validated':True,'completion':completed}))


class OfflineFlowTests(unittest.TestCase):
    def test_two_processes_keep_verification_evidence_and_reports_separate(self):
        with tempfile.TemporaryDirectory() as temp:
            workers = [subprocess.Popen([sys.executable,__file__,'--worker',temp,job],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for job in ['job-a','job-b']]
            try:
                outputs = []
                for process in workers:
                    stdout,stderr = process.communicate(timeout=20)
                    self.assertEqual(process.returncode,0,stderr)
                    outputs.append(json.loads(stdout))
                self.assertEqual({row['job'] for row in outputs},{'job-a','job-b'})
                for job,other in [('job-a','job-b'),('job-b','job-a')]:
                    evidence = json.loads((Path(temp)/job/'findings/evidence/verification.json').read_text())
                    self.assertEqual(evidence['job'],job)
                    self.assertIn(job+'-proof',evidence['result']['stdout_excerpt'])
                    self.assertNotIn(other,(Path(temp)/job/'report/security-assessment-report.md').read_text())
            finally:
                for process in workers:
                    if process.poll() is None: process.kill(); process.wait()

    def test_missing_control_cannot_verify(self):
        sandbox = ScriptedSandbox('job-a')
        result = verify('job-a',sandbox,negative=False)
        self.assertIn('error',result)
        self.assertEqual(sandbox.calls,[])

    def test_baseline_matching_proof_cannot_verify(self):
        self.assertFalse(verify('job-a',ScriptedSandbox('job-a',baseline_matches=True))['validated'])

    def test_failed_or_incomplete_command_cannot_verify(self):
        for footer in ['[DCPTN_COMPLETE exit=7]','[TIMEOUT] limit\n[DCPTN_STATUS incomplete]','[Exit code: 0]']:
            with self.subTest(footer=footer):
                self.assertFalse(verify('job-a',ScriptedSandbox('job-a',footer=footer))['validated'])

    def test_report_checker_rejects_missing_saved_evidence(self):
        content = '''---
result_kind: vulnerability
verification_status: verified
verification_rationale: Synthetic fixture only.
report_status: draft
evidence_pointer: findings/evidence/missing.txt
---
## Summary
Fixture
## Verification
Fixture
## Impact
Fixture
## Remediation
Fixture
'''
        errors = check_finding_content('findings/FIND-001.md',content,evidence_exists=lambda _: False)
        self.assertTrue(any('missing evidence' in value for value in errors),errors)


if __name__ == '__main__':
    if len(sys.argv)>1 and sys.argv[1]=='--worker': worker(Path(sys.argv[2]),sys.argv[3])
    else: unittest.main()
