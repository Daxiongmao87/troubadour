"""Isolated project desktop sessions & priority lease broker inside one sandbox (#79).

Preserves the one-container-per-account model (``troubadour-<uid>``) and the
persistent primary desktop (``DISPLAY=:1``) for the user and main agent, while
lazily provisioning temporary isolated project desktop sessions (``DISPLAY=:2..:N``)
inside the SAME container on first GUI tool use.

Guarantees:
* Separate Xvfb display, Xauthority, D-Bus session, XDG_RUNTIME_DIR, HOME,
  TMPDIR, and browser profile per project session (zero mouse/keyboard/clipboard
  or screenshot contamination across concurrent projects).
* Priority lease broker per session (user_takeover > manager > worker > subagent)
  with fair priority queuing, coherent multi-action leases, and stale-frame
  invalidation after any ownership handoff until a fresh screenshot is taken.
* Bounded per-account project desktop cap (``max_project_desktops``) with fair
  waiting queue, deadlock avoidance (parent-child yield), idle/orphan cleanup,
  and zero new host-exposed ports (proxied over the container bridge).
"""
from __future__ import annotations

import logging
import shlex
import threading
import time
from dataclasses import dataclass, field

log = logging.getLogger("troubadour.desktop_sessions")

PRIORITIES = {
    "subagent": 0,
    "worker": 1,
    "manager": 2,
    "user_takeover": 3,
}

PRIMARY_SESSION_ID = "primary"
_BASE_DISPLAY_NUM = 2
_VNC_BASE_PORT = 5900
_NOVNC_BASE_PORT = 6080


class DesktopSessionError(RuntimeError):
    """Raised when a session or lease cannot be acquired or is stale."""

    def __init__(self, message: str, code: str = "desktop_error"):
        super().__init__(message)
        self.code = code


@dataclass
class DesktopSession:
    user_id: int
    session_id: str
    display_num: int
    kind: str  # "primary" | "project"
    project_id: int | None = None
    title: str = "Primary desktop"
    xauth: str = ""
    runtime_dir: str = ""
    home_dir: str = ""
    chrome_dir: str = ""
    firefox_dir: str = ""
    tmp_dir: str = ""
    dbus_addr: str = ""
    vnc_port: int = 5900
    novnc_port: int = 6080
    provisioned: bool = False
    created_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)
    # Lease & ownership tracking
    holder_id: str | None = None
    holder_role: str | None = None
    holder_priority: int = -1
    holder_parent: str | None = None
    lease_acquired_at: float = 0.0
    lease_expires_at: float = 0.0
    generation: int = 0
    handoffs: int = 0
    observed_gen_by_holder: dict[str, int] = field(default_factory=dict)

    @property
    def display(self) -> str:
        return f":{self.display_num}"

    def env_prefix(self) -> str:
        """Shell environment prefix isolating this session inside the container."""
        if self.kind == "primary":
            return "DISPLAY=:1 "
        parts = [f"DISPLAY={shlex.quote(self.display)}"]
        if self.xauth:
            parts.append(f"XAUTHORITY={shlex.quote(self.xauth)}")
        if self.runtime_dir:
            parts.append(f"XDG_RUNTIME_DIR={shlex.quote(self.runtime_dir)}")
        if self.home_dir:
            parts.append(f"XDG_CONFIG_HOME={shlex.quote(self.home_dir + '/.config')}")
            parts.append(f"XDG_CACHE_HOME={shlex.quote(self.home_dir + '/.cache')}")
        if self.tmp_dir:
            parts.append(f"TMPDIR={shlex.quote(self.tmp_dir)}")
        if self.dbus_addr:
            parts.append(f"DBUS_SESSION_BUS_ADDRESS={shlex.quote(self.dbus_addr)}")
        return " ".join(parts) + " "

    def wrap_app_command(self, app_cmd: str) -> str:
        """Inject isolated browser profile flags for project desktop sessions."""
        cmd = str(app_cmd or "").strip()
        if self.kind == "primary" or not cmd:
            return cmd
        low = cmd.lower()
        if any(b in low for b in ("chromium", "google-chrome", "chrome")) and "--user-data-dir" not in low:
            return f"{cmd} --user-data-dir={shlex.quote(self.chrome_dir)} --no-first-run"
        if "firefox" in low and "-profile" not in low and "--profile" not in low:
            return f"{cmd} --no-remote -profile {shlex.quote(self.firefox_dir)}"
        return cmd

    def to_public(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        lease_active = bool(self.holder_id and (self.lease_expires_at <= 0 or now < self.lease_expires_at))
        return {
            "session_id": self.session_id,
            "kind": self.kind,
            "project_id": self.project_id,
            "title": self.title,
            "display": self.display,
            "novnc_port": self.novnc_port,
            "provisioned": self.provisioned,
            "generation": self.generation,
            "handoffs": self.handoffs,
            "holder_id": self.holder_id if lease_active else None,
            "holder_role": self.holder_role if lease_active else None,
            "user_takeover": bool(lease_active and self.holder_role == "user_takeover"),
            "last_used_at": self.last_used_at,
            "viewer_url": (
                "/desktop/vnc.html"
                if self.kind == "primary"
                else f"/desktop/sessions/{self.session_id}/vnc.html"
            ),
            "ws_path": (
                "desktop/websockify"
                if self.kind == "primary"
                else f"desktop/sessions/{self.session_id}/websockify"
            ),
        }


@dataclass
class _Waiter:
    holder_id: str
    role: str
    priority: int
    session_id: str
    project_id: int | None
    enqueued_at: float
    event: threading.Event = field(default_factory=threading.Event)
    reason: str = "waiting for desktop session"


class DesktopSessionBroker:
    """Per-account desktop session registry, provisioner, and priority lease broker."""

    def __init__(self, *, max_project_desktops: int = 2, idle_s: float = 900.0,
                 lease_s: float = 120.0):
        self.max_project_desktops = max(1, int(max_project_desktops))
        self.idle_s = float(idle_s)
        self.lease_s = float(lease_s)
        self._lock = threading.RLock()
        self._sessions: dict[tuple[int, str], DesktopSession] = {}
        self._waiters: dict[int, list[_Waiter]] = {}
        self._next_display: dict[int, int] = {}

    @staticmethod
    def session_id_for_project(project_id: int | None) -> str:
        return PRIMARY_SESSION_ID if not project_id else f"project-{int(project_id)}"

    def _primary(self, user_id: int) -> DesktopSession:
        key = (int(user_id), PRIMARY_SESSION_ID)
        sess = self._sessions.get(key)
        if sess is None:
            sess = DesktopSession(
                user_id=int(user_id), session_id=PRIMARY_SESSION_ID,
                display_num=1, kind="primary", project_id=None,
                title="Primary desktop (:1)", vnc_port=5900, novnc_port=6080,
                provisioned=True,
            )
            self._sessions[key] = sess
        return sess

    def _alloc_display_num(self, user_id: int) -> int:
        used = {s.display_num for (u, _), s in self._sessions.items() if u == user_id}
        num = _BASE_DISPLAY_NUM
        while num in used:
            num += 1
        return num

    def _expire_leases_locked(self, user_id: int, now: float) -> None:
        for (u, _), s in self._sessions.items():
            if u == user_id and s.holder_id and s.lease_expires_at > 0 and now >= s.lease_expires_at:
                s.holder_id = None
                s.holder_role = None
                s.holder_priority = -1
                s.holder_parent = None
                s.lease_expires_at = 0.0

    def _active_project_sessions_locked(self, user_id: int) -> list[DesktopSession]:
        return [
            s for (u, _), s in self._sessions.items()
            if u == user_id and s.kind == "project"
        ]

    def _yield_parent_slot_if_deadlocked_locked(self, user_id: int, parent_holder: str | None,
                                                sandbox) -> bool:
        """Prevent deadlock when a parent holding a scarce project slot waits on a child."""
        if not parent_holder:
            return False
        for s in self._active_project_sessions_locked(user_id):
            if s.holder_id == parent_holder:
                # Release parent's lease and, if cap is full, yield its slot cleanly.
                s.holder_id = None
                s.holder_role = None
                s.holder_priority = -1
                s.holder_parent = None
                s.lease_expires_at = 0.0
                s.generation += 1
                s.handoffs += 1
                if len(self._active_project_sessions_locked(user_id)) >= self.max_project_desktops:
                    self._teardown_session_locked(s, sandbox)
                    self._sessions.pop((user_id, s.session_id), None)
                return True
        return False

    def acquire(self, user_id: int, sandbox, *, session_id: str = PRIMARY_SESSION_ID,
                project_id: int | None = None, title: str = "",
                holder_id: str, role: str = "worker",
                parent_holder_id: str | None = None,
                wait_s: float = 0.0, now: float | None = None) -> DesktopSession:
        """Lazily provision (if needed) and acquire an exclusive priority lease."""
        uid = int(user_id)
        sid = session_id or self.session_id_for_project(project_id)
        prio = PRIORITIES.get(role, PRIORITIES["worker"])
        deadline = time.monotonic() + max(0.0, float(wait_s))
        waiter: _Waiter | None = None

        while True:
            t_now = time.time() if now is None else now
            with self._lock:
                self._expire_leases_locked(uid, t_now)
                sess = self._primary(uid) if sid == PRIMARY_SESSION_ID else self._sessions.get((uid, sid))

                # Lazy project session provisioning with per-account slot cap
                if sess is None:
                    active = self._active_project_sessions_locked(uid)
                    if len(active) >= self.max_project_desktops:
                        # Reap any idle unheld session first
                        reclaimed = False
                        for cand in list(active):
                            if not cand.holder_id and (t_now - cand.last_used_at) >= self.idle_s:
                                self._teardown_session_locked(cand, sandbox)
                                self._sessions.pop((uid, cand.session_id), None)
                                reclaimed = True
                                break
                        if not reclaimed:
                            reclaimed = self._yield_parent_slot_if_deadlocked_locked(
                                uid, parent_holder_id, sandbox,
                            )
                    if len(self._active_project_sessions_locked(uid)) >= self.max_project_desktops:
                        if time.monotonic() >= deadline:
                            if waiter is not None:
                                self._remove_waiter_locked(uid, waiter)
                            raise DesktopSessionError(
                                f"waiting for desktop slot ({self.max_project_desktops}/{self.max_project_desktops} project desktops in use)",
                                code="slot_cap",
                            )
                        if waiter is None:
                            waiter = _Waiter(
                                holder_id=holder_id, role=role, priority=prio,
                                session_id=sid, project_id=project_id,
                                enqueued_at=t_now, reason="waiting for desktop slot",
                            )
                            self._waiters.setdefault(uid, []).append(waiter)
                    else:
                        dnum = self._alloc_display_num(uid)
                        sess = DesktopSession(
                            user_id=uid, session_id=sid, display_num=dnum,
                            kind="project", project_id=project_id,
                            title=title or f"#Project_{project_id} (:{dnum})",
                            xauth=f"/tmp/tb-xauth-{dnum}",  # nosec B108 - in-container path inside isolated sandbox, not host /tmp
                            runtime_dir=f"/tmp/tb-run-{dnum}",  # nosec B108 - in-container path inside isolated sandbox
                            home_dir=f"/tmp/tb-home-{dnum}",  # nosec B108 - in-container path inside isolated sandbox
                            chrome_dir=f"/tmp/tb-chrome-{dnum}",  # nosec B108 - in-container path inside isolated sandbox
                            firefox_dir=f"/tmp/tb-ff-{dnum}",  # nosec B108 - in-container path inside isolated sandbox
                            tmp_dir=f"/tmp/tb-tmp-{dnum}",  # nosec B108 - in-container path inside isolated sandbox
                            vnc_port=_VNC_BASE_PORT + dnum,
                            novnc_port=_NOVNC_BASE_PORT + dnum,
                        )
                        self._provision_session_locked(sess, sandbox)
                        self._sessions[(uid, sid)] = sess

                if sess is not None:
                    can_take = (
                        sess.holder_id is None
                        or sess.holder_id == holder_id
                        or prio > sess.holder_priority
                        or (parent_holder_id and sess.holder_id == parent_holder_id)
                    )
                    if can_take:
                        prev_holder = sess.holder_id
                        if prev_holder != holder_id:
                            if prev_holder is not None or sess.generation > 0:
                                sess.handoffs += 1
                            sess.generation += 1
                        sess.holder_id = holder_id
                        sess.holder_role = role
                        sess.holder_priority = prio
                        sess.holder_parent = parent_holder_id
                        sess.lease_acquired_at = t_now
                        sess.lease_expires_at = (
                            0.0 if role == "user_takeover" else t_now + self.lease_s
                        )
                        sess.last_used_at = t_now
                        if waiter is not None:
                            self._remove_waiter_locked(uid, waiter)
                        return sess
                    if time.monotonic() >= deadline:
                        if waiter is not None:
                            self._remove_waiter_locked(uid, waiter)
                        raise DesktopSessionError(
                            f"desktop session {sid} is currently controlled by "
                            f"{sess.holder_role} ({sess.holder_id})",
                            code="session_busy",
                        )
                    if waiter is None:
                        waiter = _Waiter(
                            holder_id=holder_id, role=role, priority=prio,
                            session_id=sid, project_id=project_id,
                            enqueued_at=t_now,
                            reason=f"waiting for {sess.holder_role} on {sid}",
                        )
                        self._waiters.setdefault(uid, []).append(waiter)

            rem = max(0.01, min(0.15, deadline - time.monotonic()))
            if waiter is not None:
                waiter.event.wait(rem)
                waiter.event.clear()

    def _remove_waiter_locked(self, user_id: int, waiter: _Waiter) -> None:
        lst = self._waiters.get(user_id)
        if lst and waiter in lst:
            lst.remove(waiter)

    def _wake_waiters_locked(self, user_id: int) -> None:
        lst = self._waiters.get(user_id) or []
        lst.sort(key=lambda w: (-w.priority, w.enqueued_at))
        for w in lst:
            w.event.set()

    def record_observation(self, user_id: int, session_id: str, holder_id: str) -> None:
        """Mark that ``holder_id`` observed the current session generation."""
        with self._lock:
            sess = self._sessions.get((int(user_id), session_id))
            if sess is not None:
                sess.observed_gen_by_holder[holder_id] = sess.generation
                sess.last_used_at = time.time()

    def check_mutation_fresh(self, user_id: int, session_id: str, holder_id: str) -> None:
        """Refuse mutating GUI actions if ownership changed since holder's last screenshot."""
        with self._lock:
            sess = self._sessions.get((int(user_id), session_id))
            if sess is None:
                return
            if sess.holder_id != holder_id:
                raise DesktopSessionError(
                    f"lost desktop lease on {session_id} (now held by {sess.holder_role or 'none'})",
                    code="lease_lost",
                )
            if sess.handoffs > 0:
                obs = sess.observed_gen_by_holder.get(holder_id, -1)
                if obs < sess.generation:
                    raise DesktopSessionError(
                        f"stale desktop view on {session_id} after ownership handoff "
                        f"(observed gen {obs}, current gen {sess.generation}): "
                        "take a fresh desktop.screenshot before performing mutating actions",
                        code="stale_frame",
                    )

    def release_holder(self, user_id: int, holder_id: str, session_id: str | None = None) -> int:
        """Release all (or one) lease held by ``holder_id``."""
        uid = int(user_id)
        released = 0
        with self._lock:
            for (u, sid), s in self._sessions.items():
                if u != uid:
                    continue
                if session_id and sid != session_id:
                    continue
                if s.holder_id == holder_id:
                    s.holder_id = None
                    s.holder_role = None
                    s.holder_priority = -1
                    s.holder_parent = None
                    s.lease_expires_at = 0.0
                    s.generation += 1
                    s.handoffs += 1
                    released += 1
            if released:
                self._wake_waiters_locked(uid)
        return released

    def user_takeover(self, user_id: int, session_id: str, sandbox=None) -> DesktopSession:
        """Give the authenticated owner immediate top-priority control of a session."""
        return self.acquire(
            user_id, sandbox, session_id=session_id,
            holder_id=f"user:{int(user_id)}", role="user_takeover",
        )

    def user_release(self, user_id: int, session_id: str) -> bool:
        return self.release_holder(user_id, f"user:{int(user_id)}", session_id=session_id) > 0

    def release_project(self, user_id: int, project_id: int, sandbox=None) -> bool:
        """Tear down a project's isolated desktop session cleanly (preserving workspace)."""
        uid = int(user_id)
        sid = self.session_id_for_project(project_id)
        with self._lock:
            sess = self._sessions.pop((uid, sid), None)
            if sess is None:
                return False
            self._teardown_session_locked(sess, sandbox)
            self._wake_waiters_locked(uid)
            return True

    def reclaim_idle(self, sandbox=None, now: float | None = None) -> list[str]:
        """Reap expired leases and idle unheld project desktop sessions."""
        t_now = time.time() if now is None else now
        reaped: list[str] = []
        with self._lock:
            users = {u for u, _ in self._sessions}
            for uid in users:
                self._expire_leases_locked(uid, t_now)
            for key, sess in list(self._sessions.items()):
                if sess.kind != "project":
                    continue
                if sess.holder_id is None and (t_now - sess.last_used_at) >= self.idle_s:
                    self._teardown_session_locked(sess, sandbox)
                    self._sessions.pop(key, None)
                    reaped.append(sess.session_id)
                    self._wake_waiters_locked(sess.user_id)
        return reaped

    def get_session(self, user_id: int, session_id: str) -> DesktopSession | None:
        uid = int(user_id)
        with self._lock:
            if session_id == PRIMARY_SESSION_ID:
                return self._primary(uid)
            return self._sessions.get((uid, session_id))

    def snapshot(self, user_id: int, now: float | None = None) -> dict:
        """Owner-scoped inventory of primary + active project sessions and waiting queue."""
        uid = int(user_id)
        t_now = time.time() if now is None else now
        with self._lock:
            self._expire_leases_locked(uid, t_now)
            primary = self._primary(uid)
            sessions = [primary.to_public(t_now)]
            for (u, sid), s in sorted(self._sessions.items()):
                if u == uid and sid != PRIMARY_SESSION_ID:
                    sessions.append(s.to_public(t_now))
            waiters = [
                {
                    "holder_id": w.holder_id, "role": w.role,
                    "session_id": w.session_id, "project_id": w.project_id,
                    "reason": w.reason, "waiting_s": round(max(0.0, t_now - w.enqueued_at), 1),
                }
                for w in (self._waiters.get(uid) or [])
            ]
            active_proj = sum(1 for s in sessions if s["kind"] == "project")
            return {
                "max_project_desktops": self.max_project_desktops,
                "active_project_desktops": active_proj,
                "sessions": sessions,
                "waiting": waiters,
            }

    def project_wait_status(self, user_id: int, project_id: int) -> str | None:
        uid = int(user_id)
        sid = self.session_id_for_project(project_id)
        with self._lock:
            for w in (self._waiters.get(uid) or []):
                if w.project_id == project_id or w.session_id == sid:
                    return w.reason
        return None

    # -- container provisioning & teardown ------------------------------------

    def _provision_session_locked(self, sess: DesktopSession, sandbox) -> None:
        """Start isolated Xvfb + xauth + dbus + x11vnc + websockify inside the same container."""
        if sandbox is None or not hasattr(sandbox, "run"):
            sess.provisioned = True
            return
        d = sess.display
        n = sess.display_num
        vnc_pass = ""
        if hasattr(sandbox, "vnc_password"):
            try:
                vnc_pass = str(sandbox.vnc_password(sess.user_id) or "")
            except Exception:  # noqa: BLE001
                vnc_pass = ""
        setup_cmd = (
            f"mkdir -p {shlex.quote(sess.runtime_dir)} {shlex.quote(sess.home_dir + '/.config')} "
            f"{shlex.quote(sess.home_dir + '/.cache')} {shlex.quote(sess.chrome_dir)} "
            f"{shlex.quote(sess.firefox_dir)} {shlex.quote(sess.tmp_dir)} && "
            f"chmod 700 {shlex.quote(sess.runtime_dir)} && "
            f"rm -f {shlex.quote(sess.xauth)} && "
            f"cookie=$(mcookie 2>/dev/null || python3 -c 'import secrets; print(secrets.token_hex(16))') && "
            f"xauth -f {shlex.quote(sess.xauth)} add {shlex.quote(d)} . \"$cookie\" 2>/dev/null || true; "
            f"(Xvfb {shlex.quote(d)} -screen 0 1600x900x24 -auth {shlex.quote(sess.xauth)} -nolisten tcp "
            f">/dev/null 2>&1 & echo $! > {shlex.quote(sess.runtime_dir + '/xvfb.pid')}); "
            f"for i in 1 2 3 4 5 6 7 8 9 10; do [ -S /tmp/.X11-unix/X{n} ] && break; sleep 0.1; done; "
            f"if command -v dbus-daemon >/dev/null 2>&1; then "
            f"  dbus-daemon --session --fork --print-address --print-pid={shlex.quote(sess.runtime_dir + '/dbus.pid')} "
            f"  > {shlex.quote(sess.runtime_dir + '/dbus.addr')} 2>/dev/null || true; "
            f"fi; "
            f"if [ -n {shlex.quote(vnc_pass)} ]; then "
            f"  umask 077 && printf '%s\\n' {shlex.quote(vnc_pass)} > {shlex.quote(sess.runtime_dir + '/vnc.pass')}; "
            f"  VNC_AUTH=\"-passwdfile {sess.runtime_dir}/vnc.pass\"; "
            f"else VNC_AUTH=\"-nopw\"; fi; "
            f"if command -v x11vnc >/dev/null 2>&1; then "
            f"  (x11vnc -display {shlex.quote(d)} -auth {shlex.quote(sess.xauth)} "
            f"   -rfbport {sess.vnc_port} -localhost $VNC_AUTH -forever -shared "
            f"   >/dev/null 2>&1 & echo $! > {shlex.quote(sess.runtime_dir + '/x11vnc.pid')}); "
            f"fi; "
            f"if command -v websockify >/dev/null 2>&1; then "
            f"  (websockify --web /usr/share/novnc 0.0.0.0:{sess.novnc_port} 127.0.0.1:{sess.vnc_port} "
            f"   >/dev/null 2>&1 & echo $! > {shlex.quote(sess.runtime_dir + '/websockify.pid')}); "
            f"fi; "
            f"cat {shlex.quote(sess.runtime_dir + '/dbus.addr')} 2>/dev/null || true"
        )
        res = sandbox.run(sess.user_id, setup_cmd, timeout=20)
        out = str((res or {}).get("out") or "").strip().splitlines()
        if out and out[0].startswith("unix:"):
            sess.dbus_addr = out[0].strip()
        sess.provisioned = True

    def _teardown_session_locked(self, sess: DesktopSession, sandbox) -> None:
        """Stop all session daemons and remove temp session dirs (workspace untouched)."""
        if sess.kind == "primary" or sandbox is None or not hasattr(sandbox, "run"):
            return
        rdir = shlex.quote(sess.runtime_dir)
        cleanup = (
            f"for pf in {rdir}/websockify.pid {rdir}/x11vnc.pid {rdir}/dbus.pid {rdir}/xvfb.pid; do "
            f"  [ -f \"$pf\" ] && kill $(cat \"$pf\") 2>/dev/null || true; "
            f"done; "
            f"rm -rf {shlex.quote(sess.xauth)} {rdir} {shlex.quote(sess.home_dir)} "
            f"{shlex.quote(sess.chrome_dir)} {shlex.quote(sess.firefox_dir)} {shlex.quote(sess.tmp_dir)}"
        )
        try:
            sandbox.run(sess.user_id, cleanup, timeout=10)
        except Exception:  # noqa: BLE001
            log.debug("desktop session teardown ignored for %s", sess.session_id)
