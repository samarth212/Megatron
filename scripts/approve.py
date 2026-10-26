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
import programs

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
    parser.add_argument('--program', required=True)
    args = parser.parse_args()
    if args.program == 'local-lab':
        print('local-lab is auto-approved (synthetic fixture); nothing to do.')
        return
    programs.load(ROOT, args.program)  # fail closed on invalid admission
    engagement = ROOT / '.local/engagement'
    roe = engagement / 'plan/roe.json'
    if not roe.is_file():
        raise SystemExit('roe.json missing; run "make configure" first.')
    approve(engagement / '.red-approved', roe)
    print(f'Approved roe.json for {args.program}. Run "make up" then "make preflight".')


if __name__ == '__main__':
    main()
