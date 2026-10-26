#!/usr/bin/env python3
"""Run Compose for one selected job; never change another job's stack."""
import argparse
from pathlib import Path
import shutil
import subprocess

import jobs

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--job')
    parser.add_argument('arguments', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    job = jobs.selected(ROOT, args.job)
    arguments = args.arguments
    if arguments[:1] == ['--']:
        arguments = arguments[1:]
    if not arguments:
        parser.error('a compose command is required')
    command = jobs.compose(job, shutil.which('docker') or '/usr/local/bin/docker')
    raise SystemExit(subprocess.call(command + arguments, cwd=ROOT, env=jobs.deployment_environment(job)))


if __name__ == '__main__':
    main()
