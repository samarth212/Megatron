#!/usr/bin/env python3
"""Offline assessment export from committed, independently verified findings.

This does not resume a swarm, mutate its registry/OPPLAN, or mark Temporal successful.
"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath

import jobs


def digest(data):
    return hashlib.sha256(data).hexdigest()


def owned_bytes(workspace, relative):
    parts = PurePosixPath(relative)
    if parts.is_absolute() or '..' in parts.parts:
        raise ValueError('Artifact path escapes the workspace')
    path = workspace / relative
    current = workspace
    for part in parts.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError('Symlink artifact is not accepted')
    if not path.resolve().is_relative_to(workspace.resolve()):
        raise ValueError('Artifact path escapes the workspace')
    return path.read_bytes()


def assessment(workspace):
    raw = owned_bytes(workspace, 'plan/artifact-registry.json')
    registry = json.loads(raw)
    if not registry.get('materialized'):
        raise ValueError('Registry publication is incomplete')
    accepted, omitted = [], []
    for artifact in registry['artifacts'].values():
        if artifact['draft']['kind'] != 'finding':
            continue
        revisions = artifact['revisions']
        metadata = artifact['draft'].get('metadata', {})
        if metadata.get('verification_status') != 'verified' or metadata.get('report_status') != 'complete':
            omitted.append(artifact['label'])
            continue
        if not revisions or artifact['draft'] != revisions[-1]['draft']:
            raise ValueError('Finding has uncommitted edits')
        latest = revisions[-1]
        if latest['author']['role'] not in ('reporter', 'finding_reporter', 'report_drafter'):
            raise ValueError('Finding lacks a committed reporter revision')
        verifier = next((r for r in reversed(revisions[:-1])
            if r['author']['role'] in ('verifier', 'finding_verifier', 'validator')
            and r['draft']['metadata'].get('verification_status') == 'verified'), None)
        if verifier is None:
            raise ValueError('Finding lacks an independent verifier revision')
        proof = verifier['draft']['metadata'].get('verified_evidence_hashes')
        if not proof or metadata.get('verified_evidence_hashes') != proof:
            raise ValueError('Independent proof hashes are missing or changed')
        for path, expected in proof.items():
            if 'evidence' not in PurePosixPath(path).parts:
                raise ValueError('Proof must be an evidence artifact')
            if digest(owned_bytes(workspace, path)) != expected:
                raise ValueError('Saved verifier evidence differs from its committed hash')
        canonical = owned_bytes(workspace, latest['relative_path'])
        if digest(canonical) != latest['markdown_sha256']:
            raise ValueError('Canonical finding differs from its committed revision')
        accepted.append((artifact, latest))
    if not accepted:
        raise ValueError('No committed verified and reporter-complete findings to export')
    sections = ['# Security assessment — recovered draft',
        'Prepared from saved, committed findings for human review. No new investigation, '
        'verification, target requests, or model calls were performed during this recovery.',
        '## Execution status',
        'The original swarm did not finalize successfully. This report-only export does not '
        'change its Temporal result, OPPLAN, registry, or missing finalization receipt.',
        '## Scope and limitations',
        'The original approved scope and RoE remain in [scope.md](../scope.md) and '
        '[plan/roe.json](../plan/roe.json). Results describe only the saved tests and '
        'their recorded evidence; they do not establish broader access or impact. '
        'Read each finding’s caveats and redaction limits before approval.',
        '## Findings']
    for artifact, revision in accepted:
        draft = revision['draft']
        sections += [f"### {artifact['label']}: {draft['title']}",
            f"Severity: {draft['severity']}. Committed revision: {revision['revision']}. "
            f"[Canonical finding](../{revision['relative_path']}).",
            draft['body']]
    sections += ['## Coverage',
        '[Saved observations and negative results](../findings/info_observations-and-negative-results.md).',
        'Other unverified/incomplete finding records excluded: ' + (', '.join(omitted) or 'none') + '.',
        '## Human review',
        'Review the canonical findings, independent evidence, scope and caveats before any submission. '
        'Nothing was submitted externally.']
    return '\n\n'.join(sections) + '\n', {
        'status': 'report_only_complete', 'registry_sha256': digest(raw),
        'finding_uuids': [a['document_uuid'] for a, _ in accepted],
        'model_calls': 0, 'target_requests': 0, 'original_workflow_unchanged': True,
    }


def recover(job):
    with jobs.lock(job, 'controller', blocking=False):
        text, receipt = assessment(job.workspace)
        destination = job.workspace / 'report/security-assessment-report.md'
        destination.parent.mkdir(exist_ok=True)
        if destination.parent.is_symlink() or destination.is_symlink():
            raise ValueError('Report destination cannot be a symlink')
        if destination.exists():
            if destination.read_text() != text:
                raise ValueError('Existing assessment differs; refusing to overwrite it')
        else:
            with destination.open('x') as stream:
                stream.write(text)
        receipt.update(job_id=job.id, report=str(destination), report_sha256=digest(text.encode()))
        jobs.atomic_json(job.supervisor / 'report-recovery.json', receipt)
        return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job', required=True)
    args = parser.parse_args()
    print(json.dumps(recover(jobs.load(Path(__file__).resolve().parents[1], args.job)), indent=2))
