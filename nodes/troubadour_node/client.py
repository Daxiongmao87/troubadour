"""Troubadour Remote Execution Node daemon: enrollment, outbound WSS RPC, backoff (#80)."""
from __future__ import annotations

import json
import random
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from . import VERSION
from .handlers import HandlerError, detect_capabilities, detect_os_arch, execute_rpc
from .keystore import NodeKeystore
from .ws_proto import SimpleWSClient, WebSocketClosed

#: Reconnect scheduling (gh #260). A connection that was established and
#: dropped at once used to reset the backoff, so a flapping link reconnected
#: about once per second for hours (10,046 audit connects in 4h measured on
#: a self-hosted instance). Only a sustained session counts as healthy
#: again, and the delay carries equal jitter so a fleet does not reconnect
#: in lockstep. Two failure modes get two caps (review 4115/4120): a link
#: that keeps dropping right after the session was established grows to the
#: flap cap, while an unreachable server keeps the pre-#260 outage cap so
#: recovery after a server update does not regress. Evidence per cap: the
#: limit-ledger row in docs/generation-caps.md and tests/test_node_reconnect_backoff.py.
RECONNECT_BACKOFF_MIN_S = 2.0
#: Flap cap: a 300 s immediate-drop simulation gives mean 8.8 / max 10
#: connects over 2000-5000 jitter seeds (criterion 3: bounded, against the
#: ~300 observed on the flapping link); a 30 s cap would still give 17-19
#: mean/max and miss the bound.
RECONNECT_BACKOFF_MAX_S = 120.0
#: Outage cap (run_once raises): the pre-#260 value, kept so a node comes
#: back within the old bound once the server answers again (measured old
#: mean 15 s / max 30 s; one shared 120 s cap made that mean 45 s / max
#: 119 s - gh #260 criterion 4).
RECONNECT_OUTAGE_MAX_S = 30.0
RECONNECT_RESET_S = 60.0


def instance_server_url(data) -> str:
    """The normalized server_url a node process would accept from a config.

    Shared by load_instance_config and the active-release launcher, so the
    launcher falls back to bootstrap instead of exec'ing a child that would
    reject its own config.
    """
    url = str(data.get("server_url") or "").strip().rstrip("/") if isinstance(data, dict) else ""
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("instance.json has invalid server_url")
    return url


def load_instance_config(config_path: Path | None = None) -> dict:
    p = Path(config_path) if config_path is not None else (Path.cwd() / "instance.json")
    if not p.is_file():
        raise FileNotFoundError(f"instance.json not found at {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    instance_server_url(data)
    return data


def node_version(config: dict) -> str:
    """The version this node reports: its package's, else the daemon's fallback."""
    version = str(config.get("version") or "").strip()
    return version or VERSION


def _http_json(url: str, body: dict, tls_verify: bool = True, timeout: float = 15.0) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    ctx = None
    if url.startswith("https://"):
        ctx = ssl.create_default_context()
        if not tls_verify:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"detail": raw}


class NodeDaemon:
    """Outbound authenticated node client with multiplexed RPC and immediate user interrupt."""

    def __init__(self, server_url: str, name: str | None = None,
                 keystore: NodeKeystore | None = None, tls_verify: bool = True,
                 heartbeat_s: float = 20.0, version: str | None = None):
        self.server_url = server_url.rstrip("/")
        # The release this daemon came from: the downloaded package's instance.json
        # carries the server's pyproject version (node_version()); VERSION is only
        # the fallback for a checkout run with no such file.
        self.version = str(version or VERSION)
        self.name = name or socket.gethostname() or "My computer"
        self.keystore = keystore or NodeKeystore()
        self.tls_verify = tls_verify
        self.heartbeat_s = heartbeat_s
        self.stop_event = threading.Event()
        self.connected_event = threading.Event()
        self._lock = threading.Lock()
        self._ws: SimpleWSClient | None = None
        self._permissions: dict = {"sysinfo": True}
        self._paused = False
        self._local_pause = False
        self.screen_notice = None
        self.attended = None
        self._cancels: dict[str, threading.Event] = {}
        self.last_close_code: int | None = None
        self.update_config = None
        self.launch_options = []
        self.update_target = None
        self.update_error = None
        self.loaded_digest = None

    @property
    def _paused(self):
        return self._owner_paused or self._local_pause

    @_paused.setter
    def _paused(self, value):
        self._owner_paused = value

    def capabilities(self):
        caps = detect_capabilities()
        if self.attended is not None:
            caps.update(self.attended.capabilities())
        return caps

    def _ws_url(self) -> str:
        if self.server_url.startswith("https://"):
            return "wss://" + self.server_url[8:] + "/ws/nodes"
        return "ws://" + self.server_url[7:] + "/ws/nodes"

    def enroll_start(self) -> dict:
        os_name, arch = detect_os_arch()
        code, data = _http_json(
            self.server_url + "/api/nodes/enroll/start",
            {
                "device_id": self.keystore.device_id(),
                "name": self.name,
                "os": os_name,
                "arch": arch,
                "version": self.version,
                "capabilities": {**detect_capabilities(), "signed_updates": bool(self.update_config)},
            },
            tls_verify=self.tls_verify,
        )
        if code != 200:
            raise RuntimeError(f"enroll/start failed ({code}): {data}")
        return data

    def enroll_poll_once(self, enroll_id: str) -> tuple[int, dict]:
        return _http_json(
            self.server_url + "/api/nodes/enroll/poll",
            {"enroll_id": enroll_id, "device_id": self.keystore.device_id()},
            tls_verify=self.tls_verify,
        )

    def ensure_enrolled(self, open_browser: bool = True, poll_s: float = 2.0,
                        timeout_s: float = 600.0) -> dict:
        saved = self.keystore.load_token(self.server_url)
        if saved and saved.get("device_token"):
            return saved
        started = self.enroll_start()
        print(f"Troubadour Node pairing code: {started['user_code']}")
        print(f"Approve in your browser: {started['verification_url']}")
        if open_browser:
            try:
                webbrowser.open(started["verification_url"])
            except Exception:
                pass
        deadline = time.monotonic() + timeout_s
        while not self.stop_event.is_set() and time.monotonic() < deadline:
            code, res = self.enroll_poll_once(started["enroll_id"])
            if code == 200 and res.get("status") == "approved":
                backend = self.keystore.save_token(
                    self.server_url,
                    res["device_token"],
                    res["node_id"],
                    expires_at=res.get("expires_at") or 0,
                )
                print(f"Enrolled as node #{res['node_id']} (credential stored via {backend}).")
                return self.keystore.load_token(self.server_url) or res
            if code == 410:
                raise RuntimeError(f"enrollment ended: {res.get('detail')}")
            time.sleep(poll_s)
        raise TimeoutError("enrollment timed out before approval")

    def _close_desktop(self):
        if self.attended is not None:
            self.attended.close()

    def trigger_local_interrupt(self, reason: str = "interrupted by local user") -> None:
        """Immediately cancel every in-flight RPC and notify the server."""
        with self._lock:
            self._local_pause = True
            self._close_desktop()
            for ev in list(self._cancels.values()):
                ev.set()
            ws = self._ws
        if ws is not None:
            try:
                ws.send_json({"type": "user_interrupt", "reason": reason})
            except Exception:
                pass

    def resume_local(self):
        with self._lock:
            self._local_pause = False
            ws = self._ws
        if ws is not None:
            ws.send_json({"type": "user_resume"})

    def _run_rpc_worker(self, ws: SimpleWSClient, req_id: str, method: str,
                        params: dict, server_perms: dict | None) -> None:
        cancel_ev = threading.Event()
        with self._lock:
            self._cancels[req_id] = cancel_ev
            paused = self._paused or ws is not self._ws or self.stop_event.is_set()
            local_perms = dict(self._permissions)
        if isinstance(server_perms, dict):
            # Defense in depth: only honor intersection of synced local & server permissions
            eff = {}
            for k, v in local_perms.items():
                if isinstance(v, bool):
                    eff[k] = bool(v and server_perms.get(k, False))
                else:
                    eff[k] = v
        else:
            eff = local_perms
        try:
            if paused:
                raise HandlerError("node is paused locally")

            def _stream(chunk: str):
                try:
                    ws.send_json({"type": "rpc_stream", "id": req_id, "chunk": chunk})
                except Exception:
                    pass

            desktop = method in ("desktop.screenshot", "desktop.input")
            if desktop and self.screen_notice:
                if not self.screen_notice(method) or cancel_ev.is_set():
                    raise HandlerError("desktop session unavailable")
            if desktop and self.attended is not None:
                def check():
                    with self._lock:
                        if (self._ws is not ws or self._paused or self.stop_event.is_set()
                                or cancel_ev.is_set() or not isinstance(server_perms, dict)
                                or server_perms.get("desktop") is not True or eff.get("desktop") is not True
                                or self._permissions.get("desktop") is not True
                                or (method == "desktop.input" and (
                                    server_perms.get("desktop_control") is not True
                                    or eff.get("desktop_control") is not True
                                    or self._permissions.get("desktop_control") is not True))):
                            raise HandlerError("desktop request cancelled")
                    if not self.screen_notice or not self.screen_notice(method):
                        raise HandlerError("local panel unavailable")

                result = self.attended.run(method, params, ws, check,
                                           control=eff.get("desktop_control") is True
                                           and isinstance(server_perms, dict)
                                           and server_perms.get("desktop_control") is True)
            else:
                result = execute_rpc(method, params, eff, cancel_event=cancel_ev, stream_cb=_stream)
            if desktop:
                with self._lock:
                    if (self._ws is not ws or self._paused or cancel_ev.is_set()
                            or not self._permissions.get("desktop")
                            or (method == "desktop.input" and not self._permissions.get("desktop_control"))):
                        raise HandlerError("desktop request cancelled")
            ws.send_json({"type": "rpc_result", "id": req_id, "ok": True, "result": result})
        except Exception as exc:
            try:
                ws.send_json({"type": "rpc_result", "id": req_id, "ok": False, "error": str(exc)})
            except Exception:
                pass
        finally:
            with self._lock:
                self._cancels.pop(req_id, None)

    def run_once(self) -> int:
        """Connect once with stored device credential until disconnect. Returns close code."""
        cred = self.keystore.load_token(self.server_url)
        if not cred or not cred.get("device_token"):
            raise RuntimeError("not enrolled")
        ws = SimpleWSClient(
            self._ws_url(),
            headers={"Authorization": f"Bearer {cred['device_token']}"},
            tls_verify=self.tls_verify,
        )
        ws.connect()
        with self._lock:
            self._ws = ws
        hb_stop = threading.Event()
        ready_target = None
        try:
            os_name, arch = detect_os_arch()
            ws.send_json({
                "type": "hello",
                "update_error": self.update_error,
                "installed_digest": self.loaded_digest,
                "os": os_name,
                "arch": arch,
                "version": self.version,
                "capabilities": self.capabilities(),
            })

            def _hb():
                while not hb_stop.is_set():
                    if self.update_config:
                        from .updates import inspect_offer
                        result = inspect_offer(self.keystore, self.update_config)
                        if hb_stop.is_set():
                            break
                        try:
                            ws.send_json({"type": "release_offer", "offer": result})
                        except Exception:
                            break
                    if hb_stop.wait(self.heartbeat_s):
                        break
                    if self.stop_event.is_set() or ws.closed:
                        break
                    try:
                        ws.send_json({"type": "heartbeat", "capabilities": self.capabilities()})
                    except Exception:
                        break

            threading.Thread(target=_hb, daemon=True).start()
            while not self.stop_event.is_set():
                frame = ws.recv_json()
                ftype = frame.get("type")
                if ftype == "welcome":
                    with self._lock:
                        if isinstance(frame.get("permissions"), dict):
                            self._permissions = dict(frame["permissions"])
                        self._paused = bool(frame.get("paused"))
                    if self._local_pause:
                        ws.send_json({"type": "user_interrupt"})
                    self.connected_event.set()
                elif ftype == "policy_sync":
                    with self._lock:
                        self._close_desktop()
                        if isinstance(frame.get("permissions"), dict):
                            self._permissions = dict(frame["permissions"])
                        self._paused = bool(frame.get("paused"))
                        if self._paused:
                            for ev in list(self._cancels.values()):
                                ev.set()
                elif ftype == "install_release" and self.update_config:
                    with self._lock:
                        busy = self._paused or bool(self._cancels) or self.stop_event.is_set()
                    ready_target = frame.get("target") if not busy else None
                    ws.send_json({"type": "release_ready", "target": frame.get("target"),
                                  "ready": not busy})
                elif (ftype == "release_commit" and ready_target
                      and frame.get("target") == ready_target):
                    self.update_target = frame["target"]
                    return 1000
                elif ftype == "rpc_call":
                    rid = str(frame.get("id") or "")
                    threading.Thread(
                        target=self._run_rpc_worker,
                        args=(ws, rid, frame.get("method") or "",
                              frame.get("params") or {}, frame.get("permissions")),
                        daemon=True,
                    ).start()
                elif ftype == "rpc_cancel":
                    rid = str(frame.get("id") or "")
                    with self._lock:
                        ev = self._cancels.get(rid)
                    if ev is not None:
                        ev.set()
                elif ftype == "auth_error":
                    self.last_close_code = 4001
                    return 4001
            return 1000
        except WebSocketClosed as exc:
            self.last_close_code = exc.code
            return exc.code
        finally:
            hb_stop.set()
            self.connected_event.clear()
            with self._lock:
                self._ws = None
                self._close_desktop()
                for ev in list(self._cancels.values()):
                    ev.set()
            ws.close()

    def _installed_digest(self):
        if self.update_config:
            from .updates import active, root_for
            installed = active(root_for(self.keystore, self.update_config))
            if installed and installed.resolve() == Path(__file__).resolve().parents[1]:
                return installed.name
        return None

    def _install_requested(self):
        from .updates import activate, active, apply_release, launch_active, root_for
        target, self.update_target = self.update_target, None
        def interrupted():
            return self._paused or self.stop_event.is_set() or bool(self._cancels)
        try:
            if interrupted():
                raise RuntimeError("local interruption")
            root = root_for(self.keystore, self.update_config)
            previous = active(root)
            apply_release(self.keystore, self.update_config, target, interrupted)
            try:
                launch_active(self.keystore, self.update_config, self.launch_options)
                raise RuntimeError("replacement did not launch")
            except Exception:
                if previous:
                    activate(root, previous)
                else:
                    (root / "active").unlink()
                raise
        except Exception:
            # Never put an exception string or credential on the wire.
            self.update_error = target

    def run_forever(self) -> None:
        """Run outbound connection with exponential backoff; halt on revocation/expiry."""
        backoff = RECONNECT_BACKOFF_MIN_S
        established = False
        while not self.stop_event.is_set():
            started = time.monotonic()
            try:
                code = self.run_once()
                if self.update_target:
                    self._install_requested()
                    continue
                if code in (4001, 4003):
                    # Credential revoked or expired -> clear & stop (explicit re-enrollment required)
                    self.keystore.clear_token(self.server_url)
                    return
                established = True
                # Only a sustained session proves the link is healthy again;
                # a connection that drops at once must keep the backoff
                # growing (gh #260: the unconditional reset used to produce
                # ~1 connect/s for as long as a link kept flapping).
                if time.monotonic() - started >= RECONNECT_RESET_S:
                    backoff = RECONNECT_BACKOFF_MIN_S
            except Exception:
                established = False  # the server did not answer: outage cap
            # Two failure modes, two caps: a session that was established and
            # then dropped short (the #260 flap) grows to the flap cap; while
            # the server is unreachable the delay keeps the old, proven outage
            # cap, so recovery after a server update or reboot is not slowed
            # down (gh #260 criterion 4).
            cap = RECONNECT_BACKOFF_MAX_S if established else RECONNECT_OUTAGE_MAX_S
            if self.stop_event.wait(self._reconnect_delay(min(backoff, cap))):
                break
            backoff = min(cap, backoff * 2.0)

    def _reconnect_delay(self, backoff: float) -> float:
        """Equal jitter on the backoff: half fixed, half random, so flapping
        nodes do not all retry on the same tick."""
        return backoff / 2.0 + random.random() * (backoff / 2.0)

    def stop(self) -> None:
        self.stop_event.set()
        self._close_desktop()
        with self._lock:
            ws = self._ws
            for ev in list(self._cancels.values()):
                ev.set()
        if ws is not None:
            ws.close()
