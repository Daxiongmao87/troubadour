"""Offline-signed releases for the separately installed Python bootstrap."""
from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import zipfile

from .handlers import detect_os_arch


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise ValueError("expected a numeric release version")
    return tuple(map(int, value.split(".")))


def validate_origin(cfg):
    url = urlsplit(cfg["server_url"])
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.fragment or url.query or cfg.get("tls_verify") is not True):
        raise ValueError("updates require the enrolled HTTPS origin")
    if cfg["platform"] != "-".join(detect_os_arch()):
        raise ValueError("this installation targets a different platform")
    return url


def download(cfg, credential, part, dest, expected=None):
    """Never follow a redirect or accept a URL from a release document."""
    url = validate_origin(cfg)
    conn = http.client.HTTPSConnection(url.hostname, url.port)
    try:
        conn.request("GET", url.path.rstrip("/") + "/api/nodes/release/" + part,
                     headers={"Authorization": "Bearer " + credential["device_token"]})
        with conn.getresponse() as res:
            if res.status == 404:
                raise FileNotFoundError(part)
            if res.status != 200:
                raise ValueError(f"release unavailable ({res.status})")
            if expected is not None and res.length != expected:
                raise ValueError("wrong release length")
            with dest.open("xb") as out:
                shutil.copyfileobj(res, out)
    finally:
        conn.close()


def verify(directory, cfg):
    """Use the enrollment key, never an artifact-provided replacement."""
    validate_origin(cfg)
    key = bytes.fromhex(cfg["update_key"])
    if len(key) != 44 or not key.startswith(bytes.fromhex("302a300506032b6570032100")):
        raise ValueError("expected Ed25519 enrollment key")
    exe = shutil.which("openssl")
    if not exe:
        raise RuntimeError("install OpenSSL with Ed25519 support to apply updates")
    payload = directory / "release.json"
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        public = Path(tmp) / "public.der"
        public.write_bytes(key)
        subprocess.run([exe, "pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER",
                        "-inkey", str(public), "-in", str(payload),
                        "-sigfile", str(directory / "release.sig")], check=True,
                       stdout=subprocess.DEVNULL)
    offer = json.loads(payload.read_bytes())
    if (offer["protocol"] != 1 or offer["updater"] != 1 or offer["rollback"] != "previous-healthy"
            or offer["server_url"] != cfg["server_url"] or offer["platform"] != cfg["platform"]
            or (offer["os"], offer["arch"]) != detect_os_arch()
            or type(offer["size"]) is not int or offer["size"] <= 0
            or not re.fullmatch("[a-f0-9]{64}", offer["sha256"])):
        raise ValueError("incompatible release")
    version(offer["version"])
    return offer


def unpack(archive, dest, offer):
    with archive.open("rb") as src:
        if (os.fstat(src.fileno()).st_size != offer["size"]
                or hashlib.file_digest(src, "sha256").hexdigest() != offer["sha256"]):
            raise ValueError("artifact does not match signed release")
        with zipfile.ZipFile(src) as z:
            seen = set()
            for member in z.infolist():
                name = member.filename
                parts = name.split("/")
                mode = member.external_attr >> 16
                if (name != member.orig_filename or "\\" in name or ":" in name
                        or any(x in ("", ".", "..") or x.endswith((" ", "."))
                               or PureWindowsPath(x).is_reserved() for x in parts)
                        or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
                        or name.casefold() in seen):
                    raise ValueError("unsafe package entry")
                seen.add(name.casefold())
                out = dest.joinpath(*parts)
                out.parent.mkdir(parents=True, exist_ok=True)
                with z.open(member) as reader, out.open("xb") as f:
                    shutil.copyfileobj(reader, f)
                out.chmod(0o700 if mode & 0o111 else 0o600)
    cfg = json.loads((dest / "instance.json").read_bytes())
    if (any(cfg[k] != offer[k] for k in ("platform", "version", "os", "arch", "server_url"))
            or cfg.get("tls_verify") is not True):
        raise ValueError("package metadata mismatch")
    checksums = cfg["checksums"]
    actual = {}
    for path in dest.rglob("*"):
        if path.is_file() and path != dest / "instance.json":
            with path.open("rb") as f:
                actual[path.relative_to(dest).as_posix()] = hashlib.file_digest(f, "sha256").hexdigest()
    if actual != checksums or "troubadour_node/__main__.py" not in actual:
        raise ValueError("invalid package contents")
    return actual


def active(root):
    marker = root / "active"
    if not marker.exists():
        return None
    name = marker.read_text(encoding="ascii")
    if not re.fullmatch("[a-f0-9]{64}", name):
        raise ValueError("invalid active release")
    return root / name


def activate(root, dest):
    fd, name = tempfile.mkstemp(dir=root)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(dest.name)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, root / "active")
    finally:
        Path(name).unlink(missing_ok=True)


def root_for(store, cfg):
    return store.state_dir.resolve() / "versions" / hashlib.sha256(
        (cfg["server_url"] + "\n" + cfg["update_key"]).encode()).hexdigest()


def probe(dest):
    # A new interpreter must import the actual candidate, not cached modules.
    subprocess.run([sys.executable, "-I", "-c",
                    "import sys; sys.path.insert(0,sys.argv[1]); "
                    "from troubadour_node.__main__ import main; "
                    "from troubadour_node.updates import check_connection; "
                    "check_connection()", str(dest)], cwd=dest, check=True)


def check_connection():
    from .client import NodeDaemon, load_instance_config
    from .handlers import detect_capabilities
    from .ws_proto import SimpleWSClient

    cfg = load_instance_config()
    validate_origin(cfg)
    daemon = NodeDaemon(cfg["server_url"], version=cfg["version"])
    saved = daemon.keystore.load_token(daemon.server_url)
    if not saved or not detect_capabilities():
        raise RuntimeError("missing enrollment or capabilities")
    ws = SimpleWSClient(daemon._ws_url(), headers={
        "X-Troubadour-Update-Probe": "1",
        "Authorization": "Bearer " + saved["device_token"]})
    try:
        ws.connect()
        # Use the existing handshake timeout until welcome is received.
        ws._sock.settimeout(ws.timeout)
        welcome = ws.recv_json()
        if welcome.get("type") != "welcome" or welcome.get("node_id") != saved["node_id"]:
            raise RuntimeError("candidate could not confirm enrolled identity")
    finally:
        ws.close()


def inspect_offer(store, cfg):
    """Advertise only locally verified metadata. No release can nominate a URL."""
    if not cfg or not cfg.get('update_key'):
        return {'state': 'manual'}
    try:
        saved = store.load_token(cfg['server_url'])
        with tempfile.TemporaryDirectory(dir=store.state_dir) as directory:
            folder = Path(directory)
            for part in ('release.json', 'release.sig'):
                download(cfg, saved, part, folder / part)
            offer = verify(folder, cfg)
        payload = hashlib.sha256(json.dumps(cfg['checksums'], sort_keys=True).encode()).hexdigest()
        if version(offer['version']) <= version(cfg['version']) or payload == offer['payload']:
            return {'state': 'current'}
        return {'state': 'available', 'target': offer['sha256'],
                'version': offer['version'], 'notes': offer['notes']}
    except FileNotFoundError as exc:
        return {'state': 'unpublished' if str(exc) == 'release.json' else 'incompatible'}
    except (OSError, http.client.HTTPException):
        return {'state': 'unavailable'}
    except (KeyError, TypeError, ValueError, RuntimeError, subprocess.CalledProcessError):
        return {'state': 'incompatible'}


def apply_release(store, cfg, target=None, interrupted=None):
    validate_origin(cfg)
    saved = store.load_token(cfg["server_url"])
    if not saved or not cfg.get("update_key"):
        raise ValueError("enroll with a trusted update key first")
    root = root_for(store, cfg)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = root / "applying"
    lock.mkdir()
    try:
        installed = active(root)
        current = json.loads((installed / "instance.json").read_bytes()) if installed else cfg
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            staging = Path(tmp)
            for part in ("release.json", "release.sig"):
                download(cfg, saved, part, staging / part)
            offer = verify(staging, cfg)
            if target is not None and offer["sha256"] != target:
                raise ValueError("release changed")
            if version(offer["version"]) <= version(current["version"]):
                raise ValueError("release is not newer")
            archive = staging / "node.zip"
            download(cfg, saved, archive.name, archive, offer["size"])
            candidate = staging / "candidate"
            actual = unpack(archive, candidate, offer)
            package = json.loads((candidate / "instance.json").read_bytes())
            if package.get("update_key") != cfg["update_key"]:
                raise ValueError("manual key rotation required")
            if actual == current["checksums"]:
                raise ValueError("unchanged payload")
            dest = root / offer["sha256"]
            if dest.exists():
                # A previous interrupted trial never became active. Keep it
                # separate and always test the freshly verified bytes.
                dest.rename(staging / "previous-trial")
            candidate.rename(dest)
            try:
                probe(dest)
                # Commit only after a replacement process has started and
                # confirmed this node's authenticated server handshake.
                if interrupted and interrupted():
                    raise RuntimeError("local interruption")
                activate(root, dest)
            except Exception:
                dest.rename(staging / "failed")
                raise
        return offer["version"]
    finally:
        lock.rmdir()


def launch_active(store, cfg, args):
    if not cfg.get("update_key"):
        return
    dest = active(root_for(store, cfg))
    if dest is None or dest.resolve() == Path(__file__).resolve().parents[1]:
        return
    validate_origin(cfg)
    os.execv(sys.executable, [sys.executable, "-I", "-c",
             "import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); "
             "runpy.run_module('troubadour_node',run_name='__main__')",
             str(dest), "--config", str(dest / "instance.json"), *args])
