#!/usr/bin/env python3
"""Pull only the pinned external base images; built images are never pulled.

`make up` runs with --pull never by design, so the digest-pinned base images
(postgres, neo4j, nginx, python) must already be present locally. This pulls
exactly those into whatever daemon the active Docker context points at — here,
the Colima VM whose disk lives on the external drive.
"""
import pathlib
import re
import shutil
import subprocess

ROOT=pathlib.Path(__file__).resolve().parents[1]
DOCKER=shutil.which('docker') or '/usr/local/bin/docker'

def main():
    text=(ROOT/'compose.yaml').read_text()
    images=re.findall(r'image:\s*(\S+)', text)
    external=sorted({i for i in images if not i.startswith('bug-bounty-')})
    for image in external:
        print('pull', image)
        subprocess.run([DOCKER,'pull',image],check=True)
    print('Pulled', len(external), 'pinned base images')

if __name__=='__main__': main()
