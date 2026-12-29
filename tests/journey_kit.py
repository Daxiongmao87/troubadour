"""Shared scaffolding for the journey suites (docs/journeys/*.json).

Not a suite itself (no PASS/FAIL lines of its own). A journey suite
imports this, registers one function per EDGE id with ``@edge(...)``,
and calls :func:`run`. Each check gets an :class:`Env` (one private
server, a scripted LLM, a seeded account) and a viewport name, drives a
real Chromium, saves a screenshot, and returns ``(ok, detail)``.

Verdicts follow the journey contract: ``pass | fail | inconclusive |
not-run``. An edge with no check is NOT silently green: :func:`run`
prints it as ``NOTRUN <id> <reason>`` and the report keeps the count.
Every verdict is appended to ``shots/journeys/coverage.jsonl`` (shots/
is git-ignored evidence); ``tests/journey_report.py`` folds that file
over the journey definitions into the coverage matrix.

Viewports are the ones the design claims: ``d`` 1280x800, ``m`` 375x812.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
JOURNEYS = ROOT / "docs" / "journeys"
SHOTS = ROOT / "shots" / "journeys"
VIEWPORTS = {"d": {"width": 1280, "height": 800},
             "m": {"width": 375, "height": 812}}


def free_port() -> int:
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


def edge_ids(prefix="") -> list[str]:
    """Every edge id defined under docs/journeys (optionally by prefix)."""
    out: list[str] = []
    for f in sorted(JOURNEYS.glob("*.json")):
        out += [e["id"] for e in json.loads(f.read_text())["edges"]]
    return [e for e in out if e.startswith(prefix)]


def install_journey_docker_stub(tmp: Path) -> Path:
    """Provide the synthetic sandbox commands for a private browser fixture."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(
        '#!/usr/bin/env bash\nif [[ "$*" == *"ffmpeg -nostdin"* ]]; then cat >/dev/null; echo out_time_us=1000000; echo progress=end; exit 0; fi\ncase "$1" in inspect) echo running;;'
        ' port) echo "6080/tcp -> 127.0.0.1:1";; *) exit 0;; esac\n')
    (bin_dir / "docker").chmod(0o755)
    return bin_dir


class Env:
    """One private server + scripted LLM + temp DB, torn down on exit.

    ``seed(store, uid)`` runs BEFORE the server boots (one SQLite
    writer). ``steps`` is the scripted assistant message list the fake
    LLM serves in call order. The docker stub answers ``inspect`` with
    running so the desktop reads live without a container.
    """

    def __init__(self, seed=None, steps=None, stream_delay: float = 0.0,
                 chunk: int = 0, email: str = "j@e.dev"):
        self.tmp = Path(tempfile.mkdtemp(prefix="tbjn-",
                                         dir=os.environ.get("TMPDIR")))
        os.environ["TROUBADOUR_SANDBOX_ROOT"] = str(self.tmp / "sand")
        from server.db import Store
        self.port, self.fake_port = free_port(), free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.email, self.password = email, "journey-pass-1"
        self.store = Store(str(self.tmp / "d.db"))
        self.uid = self.store.create_user(self.email, self.password)
        self.store.settings_put(self.uid, {
            "base_url": f"http://127.0.0.1:{self.fake_port}/v1",
            "api_key": "k", "model": "fake", "context_window": 16384})
        self.chat = self.store.assistant_chat(self.uid)
        if seed:
            seed(self.store, self.uid, self.chat)
        self.cookie = self.store.new_session(self.uid)
        self._steps, self._delay, self._chunk = steps or [], stream_delay, chunk
        self.procs: list[subprocess.Popen] = []

    def start(self) -> "Env":
        bin_dir = install_journey_docker_stub(self.tmp)
        fenv = dict(os.environ, FAKE_STEPS=json.dumps(self._steps),
                    FAKE_STREAM_DELAY_S=str(self._delay),
                    FAKE_STREAM_CHUNK=str(self._chunk))
        self.procs.append(subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "scripts.fake_llm:app",
             "--port", str(self.fake_port), "--log-level", "warning"],
            cwd=str(ROOT), env=fenv))
        env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
                   TROUBADOUR_PORT=str(self.port),
                   TROUBADOUR_DB_PATH=str(self.tmp / "d.db"),
                   TROUBADOUR_SANDBOX_ROOT=str(self.tmp / "sand"),
                   TROUBADOUR_CRON_ENABLED="false",
                   TROUBADOUR_NIGHTLY_ENABLED="false",
                   TROUBADOUR_HEARTBEAT_ENABLED="false",
                   TROUBADOUR_SANDBOX_MODE="elastic",
                   SANDBOX_STATUS_TTL_S="0")
        env.setdefault("TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS", "127.0.0.1")
        self._srv_env = env
        self.procs.append(self._spawn_server())
        self._wait_server("boot")
        return self

    def _wait_server(self, action: str) -> None:
        from scripts.release_smoke import STARTUP_POLL_S, STARTUP_WINDOW_S

        srv = self.procs[-1]
        started = time.monotonic()
        while srv.poll() is None and time.monotonic() - started < STARTUP_WINDOW_S:
            time.sleep(STARTUP_POLL_S)
            try:
                if requests.get(self.base + "/", timeout=1).ok and srv.poll() is None:
                    return
            except requests.RequestException:
                pass
        elapsed = time.monotonic() - started
        rc = srv.poll()
        self.stop()
        raise SystemExit(f"journey server did not {action} after {elapsed:.2f}s "
                         f"(rc={rc}, log={self.tmp / 'server.log'})")

    def _spawn_server(self) -> subprocess.Popen:
        log = open(self.tmp / "server.log", "a")
        return subprocess.Popen(
            [sys.executable, "-m", "server.main"], cwd=str(ROOT),
            env=self._srv_env, stdout=log, stderr=subprocess.STDOUT)

    def outage(self) -> None:
        """Take the server away (a real outage: connections are refused)."""
        # Keep the process available to stop() if draining connections times out.
        srv = self.procs[-1]
        srv.terminate()
        srv.wait(timeout=30)
        self.procs.pop()

    def recover(self) -> None:
        """Bring the server back on the same port, database and settings."""
        self.procs.append(self._spawn_server())
        self._wait_server("come back")

    def reset_llm(self) -> None:
        requests.post(f"http://127.0.0.1:{self.fake_port}/v1/chat/"
                      "completions/reset", timeout=5)

    def stop(self) -> None:
        for p in self.procs:
            p.terminate()
        for p in self.procs:
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()

    def new_cookie(self) -> str:
        """A fresh session token for the seeded account.

        Every page gets its own: a check that signs out (or whose session
        is dropped) must not log out the checks after it.
        """
        r = requests.post(f"{self.base}/api/login", json={
            "email": self.email, "password": self.password}, timeout=10)
        r.raise_for_status()
        return r.cookies["tb_session"]

    def session(self) -> requests.Session:
        """A requests session signed in as the seeded account."""
        s = requests.Session()
        r = s.post(f"{self.base}/api/login", json={
            "email": self.email, "password": self.password}, timeout=10)
        r.raise_for_status()
        return s


class Ctx:
    """What a check receives: the env, the viewport, helpers."""

    def __init__(self, env: Env, browser, vp: str, edge_id: str):
        self.env, self.vp, self.edge_id = env, vp, edge_id
        self.browser = browser
        self.size = VIEWPORTS[vp]
        self._ctxs: list = []

    def page(self, signed_in: bool = True, dark: bool = False,
             init: str = "", clock: bool = False, reduced: bool = False,
             size=None, scale: float = 1.0, service_workers: str = "block"):
        # service_workers="block": these journeys inject failures with
        # page.route, which cannot see a service worker's fetches (Playwright's
        # documented limit). The worker itself is tested in test_offline_web.
        ctx = self.browser.new_context(
            bypass_csp=True, service_workers=service_workers,
            viewport=size or self.size, has_touch=(self.vp == "m"),
            color_scheme="dark" if dark else "light",
            reduced_motion="reduce" if reduced else "no-preference",
            device_scale_factor=scale)
        self._ctxs.append(ctx)
        if dark:
            ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
        if signed_in:
            ctx.add_cookies([{"name": "tb_session",
                              "value": self.env.new_cookie(),
                              "url": self.env.base}])
        pg = ctx.new_page()
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        if clock:
            pg.clock.install()
        if init:
            pg.add_init_script(init)
        pg.goto(self.env.base, wait_until="domcontentloaded")
        return pg

    def shot(self, pg, note: str = "") -> str:
        SHOTS.mkdir(parents=True, exist_ok=True)
        name = f"{self.edge_id}-{self.vp}{'-' + note if note else ''}.png"
        try:
            pg.screenshot(path=str(SHOTS / name))
        except Exception:
            # A transient capture protocol error is not a check failure;
            # the screenshot is evidence, so retry once before propagating.
            pg.screenshot(path=str(SHOTS / name))
        return name

    def close(self) -> None:
        for c in self._ctxs:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass


def wait_sel(pg, selector, timeout=30000, state="visible", on_retry=None):
    """Wait for a readiness selector, reloading once on timeout.

    A first load under host tail latency can stall past the wait budget
    even when the server is fine; a reload re-runs boot from a clean
    state instead of failing the check on one slow first paint. The
    selector must still become visible - the retry only buys a second
    boot, it does not weaken the assertion. ``on_retry`` runs after the
    reload, before the second wait, for state the reload itself reset
    (e.g. a drawer the reload closed).
    """
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    try:
        pg.wait_for_selector(selector, state=state, timeout=timeout)
    except PlaywrightTimeout:
        pg.reload(wait_until="domcontentloaded")
        if on_retry is not None:
            on_retry(pg)
        pg.wait_for_selector(selector, state=state, timeout=timeout)


REGISTRY: list[tuple[str, tuple, object]] = []
NOT_RUN: dict[str, str] = {}


def edge(edge_id: str, vps=("d", "m")):
    """Register ``fn(ctx) -> (ok: bool, detail: str)`` for an edge."""
    def deco(fn):
        REGISTRY.append((edge_id, tuple(vps), fn))
        return fn
    return deco


def not_run(reasons: dict[str, str]) -> None:
    NOT_RUN.update(reasons)


def checkout_sha() -> str:
    """The commit this checkout is on, or "" when git cannot say."""
    try:
        done = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], check=False, cwd=ROOT,
                              capture_output=True, text=True)
    except OSError:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def attempt_number() -> int:
    """The runner attempt this process is, set by run_all as JOURNEY_ATTEMPT."""
    raw = os.environ.get("JOURNEY_ATTEMPT", "1")
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        raise SystemExit(f"JOURNEY_ATTEMPT must be a positive integer, got {raw!r}")
    return value


def record(edge_id: str, verdict: str, detail: str = "", viewports=None) -> str:
    """One coverage.jsonl line bound to this checkout's commit and runner attempt."""
    body = {"edge": edge_id, "verdict": verdict, "detail": detail,
            "sha": checkout_sha(), "attempt": attempt_number()}
    if viewports is not None:
        body["viewports"] = list(viewports)
    return json.dumps(body)


def coverage_path() -> Path:
    """Where this process appends verdicts; run_all isolates one file per run."""
    override = os.environ.get("JOURNEY_COVERAGE")
    return Path(override) if override else SHOTS / "coverage.jsonl"


def run(env_factory, prefix: str, groups: dict | None = None,
        only_registered: bool = False) -> int:
    """Run every registered edge under ``prefix``; print + record verdicts.

    ``env_factory(group)`` builds the Env for an edge's group (a check
    registers ``fn.group = name``; default group is ``"default"``), so a
    flow that needs a different seed or scripted LLM gets its own server.
    """
    todo = [(i, v, f) for i, v, f in REGISTRY if i.startswith(prefix)]
    only = {x for x in os.environ.get("JOURNEY_ONLY", "").split(",") if x}
    if only:   # re-run a few edges: JOURNEY_ONLY=J07-E06,J09-E09
        todo = [t for t in todo if t[0] in only]
    label = prefix[0] + ".." if isinstance(prefix, tuple) else prefix or "all"
    if not todo:
        wanted = ",".join(sorted(only)) if only else str(prefix)
        print(f"FAIL no registered journey edge matched {wanted!r}", flush=True)
        print(f"JOURNEYS {label}: pass 0 fail 1 not-run 0")
        print("TOTAL 0 FAIL 1")
        return 2
    attempt_number()  # refuse a malformed runner attempt before launching a browser
    from playwright.sync_api import sync_playwright
    SHOTS.mkdir(parents=True, exist_ok=True)
    cov_path = coverage_path()
    cov_path.parent.mkdir(parents=True, exist_ok=True)
    cov = open(cov_path, "a")
    envs: dict[str, Env] = {}
    fails = 0
    covered = {i for i, _, _ in todo}
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            for eid, vps, fn in todo:
                grp = getattr(fn, "group", "default")
                if grp not in envs:
                    envs[grp] = env_factory(grp).start()
                oks, details = [], []
                for vp in vps:
                    ctx = Ctx(envs[grp], browser, vp, eid)
                    try:
                        ok, detail = fn(ctx)
                    except Exception as exc:  # noqa: BLE001
                        ok, detail = False, f"exception {exc!r}"[:900]
                    finally:
                        ctx.close()
                    oks.append(bool(ok))
                    details.append(f"{vp}:{detail}")
                ok = all(oks)
                fails += (not ok)
                print(f"{'PASS' if ok else 'FAIL'} {eid} "
                      f"[{'; '.join(details)[:220]}]", flush=True)
                cov.write(record(eid, "pass" if ok else "fail",
                                 "; ".join(details)[:400], list(vps)) + "\n")
                cov.flush()   # a killed run keeps the verdicts it earned
        finally:
            browser.close()
            for e in envs.values():
                e.stop()
    for eid in ([] if (only or only_registered) else edge_ids(prefix)):
        if eid not in covered:
            why = NOT_RUN.get(eid, "no executable check yet")
            print(f"NOTRUN {eid} {why}", flush=True)
            cov.write(record(eid, "not-run", why) + "\n")
    cov.close()
    n_pass = sum(1 for e in covered) - fails
    n_not = 0 if (only or only_registered) else len([e for e in edge_ids(prefix) if e not in covered])
    print(f"JOURNEYS {label}: pass {n_pass} fail {fails} not-run {n_not}")
    print(f"TOTAL {len(covered)} FAIL {fails}")
    return 1 if fails else 0
