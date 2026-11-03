"""Match a native finalization receipt to this job's saved report snapshot."""
import hashlib
import json
from pathlib import Path


def native_completion(job, handles, response):
    try:
        receipt = json.loads(response.get('search_receipt') or '{}')
        session = json.loads(response.get('search_state') or '{}')
        revision = response.get('plan_revision')
        if (receipt.get('schema_version') != 2 or not receipt.get('run_id')
                or receipt.get('thread_id') != handles.thread_id
                or receipt.get('run_id') != session.get('run_id')
                or session.get('status') != 'terminal'
                or receipt.get('disposition') != session.get('disposition')
                or receipt.get('plan_revision') != revision
                or session.get('reviewed_plan_revision') != revision):
            return None
        disposition = receipt.get('disposition')
        if disposition not in {'goal_met', 'scope_complete'}:
            return None
        registry_path = job.workspace/'plan/artifact-registry.json'
        if registry_path.is_symlink():
            return None
        registry = json.loads(registry_path.read_text())
        if not registry.get('materialized'):
            return None
        artifacts = registry['artifacts']
        report = artifacts[receipt['report_document_uuid']]
        saved = report['revisions'][-1]
        if (saved['revision'] != receipt['report_revision'] or report['draft'] != saved['draft']
                or saved['draft']['kind'] != 'assessment_report'
                or saved['markdown_sha256'] != receipt['report_sha256']):
            return None
        def owned(relative, expected_hash):
            path = job.workspace/relative
            if (Path(relative).is_absolute() or '..' in Path(relative).parts or path.is_symlink()
                    or not path.resolve().is_relative_to(job.workspace.resolve()) or not path.is_file()):
                raise ValueError('Unowned native artifact')
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
                raise ValueError('Native artifact changed after finalization')
            return str(path.relative_to(job.root))
        report_path = owned(saved['relative_path'], receipt['report_sha256'])
        goals = receipt['goal_finding_uuids']
        if not isinstance(goals, list) or (disposition == 'goal_met' and not goals):
            return None
        findings = []
        links = saved['draft']['links']
        for identifier in goals:
            finding = artifacts[identifier]
            version = finding['revisions'][-1]
            if (finding['draft'] != version['draft']
                    or version['draft']['metadata'].get('verification_status') != 'verified'
                    or not any(link['document_uuid'] == identifier
                        and link['revision'] == version['revision']
                        and link['content_hash'] == version['content_hash'] for link in links)):
                return None
            findings.append(owned(version['relative_path'], version['markdown_sha256']))
        return {'reports': [report_path], 'verified': findings, 'disposition': disposition}
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None
