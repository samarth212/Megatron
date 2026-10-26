#!/usr/bin/env python3
"""Explicit operator approval of the compiled roe.json for a live program.

local-lab is auto-approved (synthetic fixture). Live programs require this
step after every roe.json change: approval is an exact-byte digest, so any
scope edit silently invalidates the previous approval and preflight fails
closed until the operator approves again.
"""
import argparse
import hashlib
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import jobs

ROOT = pathlib.Path(__file__).resolve().parents[1]


def approve(path, roe_path=None):
    """Write the exact-byte digest marker for roe_path at the marker path/directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256((roe_path or path).read_bytes()).hexdigest()
    content = 'roe:' + digest + '\n'
    if path.is_dir():
        (path / 'approved').write_text(content)
    else:
        path.write_text(content)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--program', help='must match the selected job')
    parser.add_argument('--job')
    args = parser.parse_args()
    job = jobs.selected(ROOT, args.job)
    if args.program and args.program != job.program:
        raise ValueError('approval program does not match the selected job')
    if job.profile == 'lab':
        print('local-lab is auto-approved (synthetic fixture); nothing to do.')
        return
    # Validate the saved program, not another program's current source files.
    import programs
    import json
    program = json.loads((job.directory / 'program.json').read_text()) if job.id else programs.load(ROOT, job.program)
    programs.validate(program, job.workspace)
    engagement = job.workspace
    roe = engagement / 'plan/roe.json'
    if not roe.is_file():
        raise SystemExit('roe.json missing; run "make configure" first.')
    if json.loads(roe.read_text()).get('engagement_name') != job.engagement:
        raise ValueError('RoE does not belong to the selected job')
    approve(engagement / '.red-approved', roe)
    print(f'Approved roe.json for {job.engagement}. Run "make up" then "make preflight".')


if __name__ == '__main__':
    main()
