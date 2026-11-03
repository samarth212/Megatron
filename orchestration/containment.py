"""Fence external calls and stop the isolated job runtime, including child work."""
from dataclasses import asdict
import json
import shutil
import subprocess

import jobs


class Containment:
    def __init__(self, run=None):
        self.run = run or subprocess.run

    def command(self, job, arguments, timeout=8):
        result = self.run(arguments, cwd=job.root,
            capture_output=True, text=True, timeout=timeout)
        if result.returncode:
            raise RuntimeError('Job containment command failed')
        return result.stdout

    @staticmethod
    def docker():
        return shutil.which('docker') or '/usr/local/bin/docker'

    def fence(self, job, handles):
        directory = job.directory / 'gateway'
        if directory.is_dir():
            try:
                jobs.atomic_json(directory / 'stop.json', {**asdict(handles), 'revoked': True})
            except OSError:
                pass  # Physical shutdown must still be attempted.
        boundary = {'target-readonly', 'model-cap', 'litellm', 'sandbox', 'sandbox-live'}
        identities = [item['Id'] for item in self.containers(job)
            if item['Config']['Labels'].get('com.docker.compose.service') in boundary]
        if identities:
            self.command(job, [self.docker(), 'stop', '--timeout', '2', *identities], timeout=12)

    def containers(self, job):
        docker = self.docker()
        identities = self.command(job, [docker, 'ps', '-aq', '--no-trunc', '--filter',
            'label=com.docker.compose.project=' + job.project]).split()
        if not identities:
            return []
        info = json.loads(self.command(job, [docker, 'inspect', *identities]))
        if (len(info) != len(identities) or {item.get('Id') for item in info} != set(identities)
                or any(item.get('Config', {}).get('Labels', {}).get('com.docker.compose.project') != job.project for item in info)):
            raise RuntimeError('Cannot verify job container identity')
        return info

    def halt(self, job, handles):
        # Keep evidence and volumes. Stop only this job's Compose project.
        identities = [item['Id'] for item in self.containers(job)]
        if identities:
            self.command(job, [self.docker(), 'stop', '--timeout', '2', *identities], timeout=25)
        return all(item.get('State', {}).get('Running') is False
            and not item.get('State', {}).get('Restarting', False)
            for item in self.containers(job))
