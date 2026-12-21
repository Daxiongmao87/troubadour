"""HTTPS for the J13 walk: E01, E02, E21 and E23 ask for an https address.

A throwaway certificate authority signs a certificate for 10.0.2.2, and a small
TLS front on this host passes the app's connections on to a test server. Only
the emulator learns to trust that authority, and only after the app has refused
the same address without it: the APK and its trust rules are the shipped ones.
close() deletes the keys and takes the trust back, also on a kept emulator.
"""
import contextlib
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from pathlib import Path

PORT = 18974
ADDRESS = f"https://10.0.2.2:{PORT}"
CHECKING = "Checking…"
APP_TIMEOUT = 8             # SetupActivity.TIMEOUT_MS, in seconds
STORE = "/apex/com.android.conscrypt/cacerts"
DEVICE = "/data/local/tmp/j13-ca"

# Android 14 reads its system authorities from a read-only module that each
# process sees through its own mounts. As root, put a copy of that directory
# plus ours over it for init and zygote; apps started later inherit it.
TRUST = f"""set -e
each() {{ for p in 1 $(pidof zygote64 zygote); do nsenter --mount=/proc/$p/ns/mnt -- "$@"; done; }}
each /system/bin/sh -c 'while umount {STORE} 2>/dev/null; do :; done'
[ $1 = add ] || {{ rm -rf {DEVICE}; echo removed; exit 0; }}
rm -rf {DEVICE}/store; mkdir -p {DEVICE}/store
cp {STORE}/* {DEVICE}/*.0 {DEVICE}/store/
chown root:root {DEVICE}/store/*; chmod 644 {DEVICE}/store/*
chcon u:object_r:system_security_cacerts_file:s0 {DEVICE}/store {DEVICE}/store/*
each mount --bind {DEVICE}/store {STORE}
echo trusted
"""


def _pump(src, dst, gate=None):
    with contextlib.suppress(OSError):
        while data := src.recv(65536):
            if gate is not None:
                gate.wait(60)
            dst.sendall(data)
    for s in (src, dst):
        with contextlib.suppress(OSError):
            s.shutdown(socket.SHUT_RDWR)


class Https:
    """The TLS front, the emulator's trust in it, and the check they allow.

    ``h`` carries the driver's own helpers (adb, wait, node, ...).
    """

    def __init__(self, emulator: str, upstream: int, port: int = PORT, **h):
        self.emulator, self.upstream = emulator, upstream
        self.h = type("Harness", (), {k: staticmethod(v) for k, v in h.items()})
        self.open = threading.Event()
        self.open.set()
        self.trusted = self.changed = False
        # The emulator reaches this host's loopback as 10.0.2.2.
        self.listener = socket.create_server(("127.0.0.1", port))
        self.temp = tempfile.TemporaryDirectory(prefix="j13-tls-")
        self.dir = Path(self.temp.name)
        try:
            self._certificates()
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(self.dir / "leaf.pem", self.dir / "leaf.key")
        except BaseException:
            self.listener.close()
            self.temp.cleanup()
            raise
        self.thread = threading.Thread(target=self._serve, args=(ctx,), daemon=True)
        self.thread.start()

    def _openssl(self, *args) -> str:
        return subprocess.run(["openssl", *args], cwd=self.dir, check=True,
                              capture_output=True, text=True).stdout

    def _certificates(self):
        self._openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key",
                      "-out", "ca.pem", "-days", "2", "-subj", "/CN=J13 throwaway CA")
        self._openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "leaf.key",
                      "-out", "leaf.csr", "-subj", "/CN=10.0.2.2")
        (self.dir / "ext").write_text("subjectAltName=IP:10.0.2.2\nextendedKeyUsage=serverAuth\n")
        self._openssl("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                      "-CAcreateserial", "-days", "2", "-extfile", "ext", "-out", "leaf.pem")
        name = self._openssl("x509", "-in", "ca.pem", "-noout", "-subject_hash_old").strip()
        self.authority = self.dir / f"{name}.0"          # the name Android looks it up by
        shutil.copy(self.dir / "ca.pem", self.authority)

    def _serve(self, ctx):
        def one(raw):
            with contextlib.suppress(OSError):           # ssl.SSLError is one too
                with ctx.wrap_socket(raw, server_side=True) as app:
                    with socket.create_connection(("127.0.0.1", self.upstream)) as server:
                        threading.Thread(target=_pump, args=(server, app), daemon=True).start()
                        # per request, not per connection: Android reuses open ones
                        _pump(app, server, self.open)

        with contextlib.suppress(OSError):               # close() ends the loop
            while True:
                threading.Thread(target=one, args=(self.listener.accept()[0],),
                                 daemon=True).start()

    @contextlib.contextmanager
    def held(self):
        """Keep the server's answer back, so the checking state can be seen."""
        self.open.clear()
        try:
            yield
        finally:
            self.open.set()

    def _store(self, action: str) -> str:
        adb = self.h.adb
        adb("root")
        time.sleep(3)
        adb("wait-for-device")
        try:
            if action == "add":
                adb("shell", "mkdir", "-p", DEVICE)
                subprocess.run(["docker", "cp", str(self.authority), f"{self.emulator}:/tmp/"],
                               check=True, capture_output=True)
                adb("push", f"/tmp/{self.authority.name}", f"{DEVICE}/")
            return adb("shell", TRUST.replace("$1", action))
        finally:
            adb("unroot")                                # the walk itself runs as before
            time.sleep(3)
            adb("wait-for-device")

    def trust(self) -> None:
        """Once per run: the app refuses the address, then the emulator trusts it."""
        if self.trusted:
            return
        h = self.h
        self._store("remove")                            # a kept emulator may hold an old one
        h.reset_app()
        h.enter_address(ADDRESS)
        h.tap("connect")

        def refused():
            return any("does not trust" in (n.get("text") or "") for n in h.ui().iter("node"))

        assert h.wait(refused, 30) and h.on_setup(), "an untrusted certificate was not refused"
        h.shot("E01_untrusted_refused")
        self.changed = True
        said = self._store("add")
        assert "trusted" in said.split(), f"the emulator did not take the test authority: {said!r}"
        self.trusted = True

    def connect(self, name: str):
        """Press Connect on an https address: checking, then that server's page.

        Returns (as the journey expects, what was seen, the open page).
        """
        h = self.h
        with self.held():
            h.tap("connect")
            pressed = time.monotonic()
            n = h.node("connect")
            label = (n.get("text"), n.get("enabled")) if n is not None else None
            h.shot(f"{name}_checking")
            held = time.monotonic() - pressed
        left = h.wait(lambda: not h.on_setup(), 30)
        if not left and held >= APP_TIMEOUT:             # a slow host: the app gave up first
            print(f"   {name}: answer held {held:.0f}s, pressing Connect again", flush=True)
            h.tap("connect")
            left = h.wait(lambda: not h.on_setup(), 30)
        warned = h.node("http_use") is not None
        page = h.cdp()
        page.wait_for("location.host !== ''", 20)
        loaded = h.has(page, "#auth-email, .composer__ta", 40000)
        origin = page.evaluate("location.origin")
        ok = (label == (CHECKING, "false") and bool(left) and not warned and loaded
              and origin == ADDRESS)
        return ok, f"Connect={label} http warning={warned} page loaded={loaded} on {origin}", page

    def close(self) -> None:
        """Undo everything. A device that no longer answers is reported, not
        raised: the caller has servers of its own to stop."""
        self.open.set()
        with contextlib.suppress(OSError):
            self.listener.shutdown(socket.SHUT_RDWR)     # wakes the blocked accept()
        self.listener.close()
        self.thread.join(10)
        self.temp.cleanup()
        if self.changed:
            try:
                said = self._store("remove")             # adb() hides a failed command
            except Exception as exc:  # noqa: BLE001
                said = repr(exc)
            if said.split() != ["removed"]:
                print(f"   the emulator may still trust the test authority: {said!r}", flush=True)


def notices(h, posts) -> list[str]:
    """Post cards while the app is in the background; the titles it then shows.

    ``posts`` is [(Env, title)]. The first job run takes what is already there
    as seen, so only the new cards can notify.
    """
    h.adb("shell", "input", "keyevent", "3")
    time.sleep(2)
    h.run_job()
    for env, title in posts:
        env.store.feed_add(env.uid, "post", title, "body")
    time.sleep(1)
    h.run_job()
    return h.notif_titles()
