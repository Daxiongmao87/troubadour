"""Sign an already reviewed node ZIP on the operator's offline machine."""
import argparse
import hashlib
import json
import shutil
import subprocess
import zipfile
from pathlib import Path


def sign(archive, key, notes, output):
    with zipfile.ZipFile(archive) as z:
        cfg = json.loads(z.read('instance.json'))
    if not cfg['server_url'].startswith('https://') or not cfg['tls_verify']:
        raise ValueError('updates require a verified HTTPS server')
    output.mkdir(parents=True, exist_ok=False)
    dest = output / 'node.zip'
    shutil.copyfile(archive, dest)
    with dest.open('rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    release = {k: cfg[k] for k in ('server_url', 'version', 'platform', 'arch', 'os')}
    payload_hash = hashlib.sha256(json.dumps(cfg['checksums'], sort_keys=True).encode()).hexdigest()
    release.update(payload=payload_hash, sha256=digest, size=dest.stat().st_size, protocol=1, updater=1,
                   notes=notes, rollback='previous-healthy')
    payload = output / 'release.json'
    payload.write_text(json.dumps(release, sort_keys=True), encoding='utf-8')
    subprocess.run(['openssl', 'pkeyutl', '-sign', '-rawin', '-inkey', str(key),
                    '-in', str(payload), '-out', str(output / 'release.sig')], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('private_key', type=Path)
    parser.add_argument('notes', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    sign(args.archive, args.private_key, args.notes.read_text(encoding='utf-8'), args.output)
