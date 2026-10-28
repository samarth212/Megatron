"""Build and verify only the sibling, user-owned Decepticon fork."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

import jobs

ROOT = Path(__file__).resolve().parents[1]
SOURCE = 'https://github.com/samarth212/Decepticon'
CONTRACT = 'megatron-local-v1'
RUNTIME_IMAGE = 'megatron-langgraph:local-fork'


def git(path, *arguments):
    return subprocess.check_output(['git', '-C', str(path), *arguments], text=True).strip()


def checkout(root=ROOT):
    path = Path(root).resolve().parent / 'Decepticon'
    if not path.is_dir():
        raise RuntimeError(f'Local Decepticon fork missing: {path}; no upstream fallback is allowed')
    if Path(git(path, 'rev-parse', '--show-toplevel')).resolve() != path.resolve():
        raise RuntimeError('Decepticon path must be its own repository root')
    origin = git(path, 'remote', 'get-url', 'origin')
    if origin not in {SOURCE, SOURCE + '.git', 'git@github.com:samarth212/Decepticon.git'}:
        raise RuntimeError('Decepticon origin is not the configured user fork; refusing upstream fallback')
    if git(path, 'status', '--porcelain'):
        raise RuntimeError('Commit local Decepticon changes before building or launching a new job')
    if not (path/'packages/decepticon/decepticon/integrations/megatron.py').is_file():
        raise RuntimeError('Selected fork branch lacks the native Megatron integration')
    return {'path': str(path), 'source': SOURCE, 'revision': git(path, 'rev-parse', 'HEAD'), 'contract': CONTRACT}


def verify_runtime(root, info):
    expected = checkout(root)
    try:
        saved = json.loads((Path(root)/'.local/decepticon-source.json').read_text())
    except (OSError, ValueError):
        raise RuntimeError('Missing local-fork build record; run make build first') from None
    if saved != expected:
        raise RuntimeError('Fork revision changed since build; rebuild before starting a new job')
    labels = info.get('Config', {}).get('Labels') or {}
    required = {'org.opencontainers.image.source': SOURCE,
                'org.opencontainers.image.revision': expected['revision'],
                'io.megatron.decepticon.contract': CONTRACT}
    if any(labels.get(key) != value for key, value in required.items()):
        raise RuntimeError('Container is not built from the current local fork; rebuild and recreate this job stack')
    return expected


def build(root=ROOT, *, runtime_only=False):
    root = Path(root).resolve()
    source = checkout(root)
    fork = Path(source['path'])
    docker = shutil.which('docker') or '/usr/local/bin/docker'
    labels = ['--label', 'org.opencontainers.image.source=' + SOURCE,
              '--label', 'org.opencontainers.image.revision=' + source['revision'],
              '--label', 'io.megatron.decepticon.contract=' + CONTRACT]

    def image(tag, dockerfile, context):
        directory = root/'.local/build-logs'
        directory.mkdir(parents=True, exist_ok=True)
        log = directory/(tag.replace(':', '-') + '.log')
        print(f'Building {tag}; log: {log}', flush=True)
        try:
            with log.open('a') as output:
                subprocess.run([docker, 'build', '--pull=false', *labels, '-t', tag,
                                '-f', str(dockerfile), str(context)], cwd=root, check=True,
                               stdout=output, stderr=subprocess.STDOUT, text=True)
        except subprocess.CalledProcessError:
            print('\n'.join(log.read_text(errors='replace').splitlines()[-35:]))
            raise RuntimeError(f'Build failed for {tag}; inspect {log}') from None

    image('megatron-decepticon-base:local-fork', fork/'containers/langgraph.Dockerfile', fork)
    image(RUNTIME_IMAGE, root/'deployment/runtime.Dockerfile', root/'deployment')
    if not runtime_only:
        image('megatron-litellm:local-fork', fork/'containers/litellm.Dockerfile', fork)
        image('megatron-sandbox-base:local-fork', fork/'containers/sandbox.Dockerfile', fork)
        image('megatron-sandbox:local-fork', root/'deployment/sandbox.Dockerfile', root/'deployment')
    if checkout(root) != source:
        raise RuntimeError('Fork changed during build; no build record published')
    jobs.atomic_json(root/'.local/decepticon-source.json', source)
    print(json.dumps(source))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['show', 'build'])
    parser.add_argument('--runtime-only', action='store_true')
    args = parser.parse_args()
    if args.action == 'show':
        print(json.dumps(checkout(), indent=2))
    else:
        build(runtime_only=args.runtime_only)
