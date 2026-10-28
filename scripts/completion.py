"""Existing saved-file completion contract, used by the Temporal monitor.

This checks saved status markers and file ownership, not vulnerability truth.
"""
import json


def verified_marker(text):
    """Read plain legacy markers and Decepticon's quoted JSON/YAML frontmatter."""
    lines = text.lstrip('\ufeff').splitlines()
    if lines and lines[0].strip() == '---':
        try:
            end = next(index for index in range(1, len(lines)) if lines[index].strip() == '---')
        except StopIteration:
            return False
        lines = lines[1:end]
    values = []
    for line in lines:
        key, separator, value = line.partition(':')
        if key != key.lstrip():
            continue  # Nested metadata is not the finding's top-level verdict.
        if separator and key.strip() in ('verification_status', '"verification_status"', "'verification_status'"):
            values.append(value.strip())
    return len(values) == 1 and values[0] in ('verified', '"verified"', "'verified'")


def saved_completion(root, workspace):
    def owned(path):
        return path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(workspace.resolve())
    reports = sorted(path for path in (workspace/'report').glob('*.md') if owned(path))
    if not reports: return None
    verified = []
    for finding in sorted((workspace/'findings').glob('*.md')):
        if not owned(finding): continue
        try: text = finding.read_text(errors='replace')
        except OSError: continue
        if verified_marker(text): verified.append(finding)
    try:
        rules = json.loads((workspace/'plan/roe.json').read_text())
        threshold = max(1,int(rules.get('stop_after_verified_findings',1)))
    except (OSError,ValueError,KeyError): threshold = 1
    if len(verified)<threshold: return None
    return {'reports':[str(path.relative_to(root)) for path in reports],
            'verified':[str(path.relative_to(root)) for path in verified]}
