"""Signed node upgrades in an isolated user directory with a local TLS server."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
import zipfile

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'nodes')]
from scripts.sign_node_release import sign
from troubadour_node import updates
from troubadour_node.handlers import detect_os_arch
from troubadour_node.keystore import NodeKeystore


def rejects(fn, error=ValueError):
    try:
        fn()
    except error:
        return
    raise AssertionError("expected refusal")


def openssl(*args):
    subprocess.run(["openssl", *args], check=True, stderr=subprocess.DEVNULL)


def run(tmp):
    store_dir = tmp / 'profile'
    tls, cert, key = tmp / 'tls', tmp / 'cert', tmp / 'key'
    folder = tmp / 'node-releases'
    folder.mkdir()
    openssl('genpkey', '-algorithm', 'Ed25519', '-out', key)
    openssl('pkey', '-in', key, '-pubout', '-outform', 'DER', '-out', folder / 'ed25519.der')
    openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=localhost',
            '-addext', 'subjectAltName=IP:127.0.0.1', '-keyout', tls, '-out', cert)
    os.environ.update(TROUBADOUR_ENV_FILE='', TROUBADOUR_DB_PATH=str(tmp / 'test.db'),
                      TROUBADOUR_SANDBOX_ROOT=str(tmp / 'sand'), SSL_CERT_FILE=str(cert),
                      TROUBADOUR_NODE_STATE_DIR=str(store_dir), TROUBADOUR_NODE_FILE_KEYSTORE='1')
    from server.app import app
    from server.deps import store
    from server import node_packages

    async def fixture(scope, receive, send):
        # Trust only the transport peer. Never expose the test account or
        # enrollment API to other machines, even behind a forwarding proxy.
        if (scope.get('client') or (None,))[0] != '127.0.0.1':
            if scope['type'] == 'websocket':
                await send({'type': 'websocket.close', 'code': 1008})
            else:
                await send({'type': 'http.response.start', 'status': 403, 'headers': []})
                await send({'type': 'http.response.body', 'body': b''})
            return
        await app(scope, receive, send)

    server = uvicorn.Server(uvicorn.Config(
        fixture, host='0.0.0.0', port=0, proxy_headers=False, lifespan='off',
        log_level='error', ssl_keyfile=str(tls), ssl_certfile=str(cert)))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        while thread.is_alive() and not server.started:
            time.sleep(.05)
        assert server.started
        url = f'https://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}'
        import asyncio
        responses = []
        async def capture(message):
            responses.append(message)
        for kind in ('http', 'websocket'):
            asyncio.run(fixture({'client': ('192.0.2.1', 1), 'type': kind,
                                 'headers': [(b'x-forwarded-for', b'127.0.0.1')]}, None, capture))
        assert responses[0]['status'] == 403 and responses[-1]['type'] == 'websocket.close'
        print('PASS nonlocal HTTP and WebSocket peers denied despite forwarded headers')
        os_name, arch = detect_os_arch()
        platform = os_name + '-' + arch
        uid = store.create_user("test@example.org", os.urandom(16).hex())
        ks = NodeKeystore()
        enrollment = store.node_enroll_start(ks.device_id(), 'test', os_name, arch, '1.0.0')
        store.node_enroll_approve(uid, enrollment['user_code'])
        approved = store.node_enroll_poll(enrollment['enroll_id'], ks.device_id())
        ks.save_token(url, approved['device_token'], approved['node_id'])
        saved = ks.load_token(url)
        def package(v):
            with patch.object(node_packages, '_instance_version', return_value=v):
                return node_packages.build_package_zip(platform, url, tmp)
        _, _, cfg = package('1.0.0')
        assert cfg['update_key'] == (folder / 'ed25519.der').read_bytes().hex()
        blob, _, _ = package('1.1.0')
        archive = tmp / 'source.zip'
        archive.write_bytes(blob)
        published = folder / platform
        sign(archive, key, 'fixture', published)
        root = updates.root_for(ks, cfg)
        update = lambda: updates.apply_release(ks, cfg)
        rejects(update)  # new version number, unchanged payload
        assert updates.active(root) is None
        print('PASS authenticated HTTPS and unchanged payload refusal')
        with patch.object(node_packages, '_readme_bytes', return_value=b'previous package'):
            _, _, cfg = package('1.0.0')
        original = tmp / 'instance.json'
        original.write_text(json.dumps(cfg), encoding='utf-8')
        command = [sys.executable, '-m', 'troubadour_node', '--config', str(original)]
        info = published / 'release.json'
        signed = info.read_bytes()
        info.write_bytes(signed + b' ')
        rejects(update, subprocess.CalledProcessError)
        info.write_bytes(signed)
        (published / 'node.zip').write_bytes(blob[:-1] + bytes([blob[-1] ^ 1]))
        rejects(update)
        (published / 'node.zip').write_bytes(blob)
        rejects(lambda: updates.verify(published, {**cfg, 'platform':'wrong'}))
        rejects(lambda: updates.verify(published, {**cfg, 'tls_verify':False}))
        print('PASS bad signature, changed archive, wrong platform and insecure transport')
        for i, name in enumerate(('../escape', '/escape', 'C:/escape', 'link', 'A')):
            bad = tmp / 'bad.zip'
            with zipfile.ZipFile(bad, 'w') as z:
                item = zipfile.ZipInfo(name)
                if name == 'link':
                    item.external_attr = stat.S_IFLNK << 16
                z.writestr(item, b'file')
                if name == 'A':
                    z.writestr('a', b'case collision')
            offer = dict(size=bad.stat().st_size, sha256=hashlib.sha256(bad.read_bytes()).hexdigest())
            rejects(lambda: updates.unpack(bad, tmp / str(i), offer))
        assert not (tmp / 'escape').exists()
        print('PASS unsafe paths, links and collisions refused')
        subprocess.run([*command, '--apply-update'], check=True, cwd=ROOT / 'nodes')
        installed = updates.active(root)
        assert (installed / 'instance.json').exists() and ks.load_token(url) == saved
        rejects(update)
        print('PASS fresh process, authenticated WSS welcome, preserved identity and replay refusal')
        from server.deps import node_broker
        from troubadour_node.ws_proto import SimpleWSClient
        node_id = approved['node_id']
        def wait_for(condition):
            deadline = time.monotonic() + SimpleWSClient('wss://localhost').timeout
            while not condition():
                assert time.monotonic() < deadline
                time.sleep(.05)
        child = subprocess.Popen([*command, '--no-browser'], cwd=ROOT / 'nodes')
        try:
            wait_for(lambda: node_broker.is_online(node_id)
                     and store.node_get(uid, node_id)['version'] == '1.1.0')
            assert child.poll() is None
            rejects(update)
        finally:
            child.terminate()
            try:
                child.wait(timeout=SimpleWSClient('wss://localhost').timeout)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise
        wait_for(lambda: not node_broker.is_online(node_id))
        assert json.loads(original.read_bytes()) == cfg and ks.load_token(url) == saved
        print('PASS original launcher reports new version and refuses live updates')
        import shutil
        shutil.rmtree(published)
        broken = tmp / 'broken'
        shutil.copytree(node_packages.NODES_SRC_DIR, broken, ignore=shutil.ignore_patterns('__pycache__'))
        (broken / '__main__.py').write_text('raise SystemExit(42)\n', encoding='utf-8')
        with patch.object(node_packages, 'NODES_SRC_DIR', broken):
            archive.write_bytes(package('1.2.0')[0])
        sign(archive, key, 'test failed restart', published)
        try:
            update()
        except subprocess.CalledProcessError as exc:
            assert exc.returncode == 42
        else:
            raise AssertionError('broken entry point was accepted')
        assert updates.active(root) == installed
        store.node_revoke(uid, approved['node_id'])
        rejects(update)
        assert updates.active(root) == installed
        print('PASS failed restart and revocation preserve healthy version')
    finally:
        server.should_exit = True
        thread.join()


def slow_drip(tmp):
    # A compromised server dripping one byte at a time must not hold the
    # download past TIMEOUT_S: read(n) blocks until n bytes or EOF, so the
    # deadline has to be enforced between single-recv reads.
    import socket
    import ssl
    tls, cert = tmp / 'drip-tls', tmp / 'drip-cert'
    openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=localhost',
            '-addext', 'subjectAltName=IP:127.0.0.1', '-keyout', tls, '-out', cert)
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, tls)

    def serve():
        try:
            with listener, context.wrap_socket(listener.accept()[0], server_side=True) as conn:
                conn.settimeout(5)
                request = b''
                while b'\r\n\r\n' not in request:
                    request += conn.recv(4096)
                conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 65536\r\n'
                             b'Connection: close\r\n\r\n')
                for _ in range(30):  # ~4.5 s of drip if the client lets it
                    conn.sendall(b'x')
                    time.sleep(.15)
        except OSError:
            pass  # client hung up at the deadline, as it should

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    cfg = {'server_url': f'https://127.0.0.1:{port}', 'tls_verify': True,
           'platform': '-'.join(detect_os_arch())}
    started = time.monotonic()
    try:
        with patch.object(updates, 'TIMEOUT_S', 1), \
                patch.dict(os.environ, SSL_CERT_FILE=str(cert)):
            updates.download(cfg, {'device_token': 'test'}, 'node.zip',
                             tmp / 'drip.bin', expected=65536)
    except ValueError as exc:
        assert 'timed out' in str(exc), exc
    else:
        raise AssertionError('slow-drip download was accepted')
    elapsed = time.monotonic() - started
    assert .8 <= elapsed < 2.5, f'download held {elapsed:.2f}s against a 1s deadline'
    thread.join(timeout=2)
    print('PASS slow-drip download refused at the deadline')


def hardening(tmp):
    # Directory entries from a rezip are accepted; a zip bomb is refused
    # before extraction; a missing active release falls back to bootstrap.
    offer = {'size': 0, 'sha256': '', 'platform': 'p', 'version': '1.0.0',
             'os': 'o', 'arch': 'a', 'server_url': 'https://example.test'}
    archive = tmp / 'pkg.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('troubadour_node/', '')
        z.writestr('troubadour_node/__main__.py', '')
        z.writestr('instance.json', json.dumps(
            {**{k: offer[k] for k in ('platform', 'version', 'os', 'arch', 'server_url')},
             'tls_verify': True,
             'checksums': {'troubadour_node/__main__.py': hashlib.sha256(b'').hexdigest()}}))
    offer.update(size=archive.stat().st_size,
                 sha256=hashlib.sha256(archive.read_bytes()).hexdigest())
    assert updates.unpack(archive, tmp / 'out', offer) == {
        'troubadour_node/__main__.py': hashlib.sha256(b'').hexdigest()}
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('big.bin', b'\0' * (updates.UNPACKED_MAX + 1))
    offer.update(size=archive.stat().st_size,
                 sha256=hashlib.sha256(archive.read_bytes()).hexdigest())
    rejects(lambda: updates.unpack(archive, tmp / 'bomb', offer))
    assert not (tmp / 'bomb' / 'big.bin').exists()
    root = tmp / 'versions'
    root.mkdir()
    (root / 'active').write_text('a' * 64, encoding='ascii')
    store = type('S', (), {'state_dir': tmp})()
    cfg = {'update_key': 'ab' * 44, 'server_url': 'https://example.test',
           'platform': '-'.join(detect_os_arch()), 'tls_verify': True}
    # Guard execv: a fallback regression must fail here, not replace the runner.
    with patch.object(updates, 'root_for', return_value=root), \
            patch.object(os, 'execv', side_effect=AssertionError('must fall back, not exec')):
        assert updates.launch_active(store, cfg, []) is None  # no exec, no crash
        (root / ('a' * 64)).mkdir()
        (root / ('a' * 64) / 'instance.json').write_text('{corrupt', encoding='utf-8')
        assert updates.launch_active(store, cfg, []) is None  # corrupt config falls back
        (root / 'active').write_text('not-a-digest', encoding='ascii')
        assert updates.launch_active(store, cfg, []) is None  # corrupt marker falls back
        (root / 'active').write_text('a' * 64, encoding='ascii')
        for bad in ({}, {'server_url': 'ftp://example.test'},
                    {'server_url': 'https://other.example.test'}):
            (root / ('a' * 64) / 'instance.json').write_text(json.dumps(bad), encoding='utf-8')
            assert updates.launch_active(store, cfg, []) is None  # bad server_url falls back
    print('PASS directory entries, zip-bomb refusal, missing-active fallback')
    slow_drip(tmp)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory))
        hardening(Path(directory))
