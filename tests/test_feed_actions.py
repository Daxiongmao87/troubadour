"""gh #43 UI slice: feed needs_you rows actionable inline.

A feed needs_you row whose ref_id names a PENDING approval renders inline
Allow/Deny (the same /api/approvals/{id} decision endpoint + payload shape
the chat approval card uses). Clicking resolves server-side; a resolved or
ref_id-less needs_you row offers none. Existing behavior is preserved: the
row click still marks seen, and chat_id rows still deep-link.

Standalone suite like tests/test_proactive_ui.py: boots the real server via
subprocess on a dedicated port with a scripted FakeLLM + docker PATH stub.
Uses TB_PORT=8934 / TB_FAKE_PORT=8935 / TB_NOVNC_PORT=8937 (unique to this
suite). Screenshots land in shots/ (gitignored) for the pending-buttons and
resolved states.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
from _feedkit import drop_onboarding
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "8934")
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8935"))
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8937"))
EMAIL = f"feedac{int(time.time())}@x.io"
PASSWORD = "feed-act-pass-1"
SHOTS = ROOT / "shots"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:140]}]" if detail else ""))


class OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class FakeLLM(BaseHTTPRequestHandler):
    """Scripted reply: assistant text, every call."""

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
        out = {"choices": [{"message": {"role": "assistant",
                                        "content": "ok"}}]}
        payload = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


def write_stub(tmp):
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'case "$1" in\n'
        '  inspect) echo running ;;\n'
        f'  port) echo "6080/tcp -> 127.0.0.1:{NOVNC_PORT}" ;;\n'
        '  exec) cat >/dev/null; echo ok ;;\n'
        'esac\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def boot_server(tmp):
    stub = write_stub(tmp)
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               STUB_LOG=str(tmp / "docker.log"),
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1",
               TROUBADOUR_NIGHTLY_ENABLED="false")
    os.environ.update({k: env[k] for k in env if k.startswith("TROUBADOUR_")})
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeLLM)
    novnc = ThreadingHTTPServer(("127.0.0.1", NOVNC_PORT), OkHandler)
    for h in (fake, novnc):
        threading.Thread(target=h.serve_forever, daemon=True).start()
    for _ in range(60):
        time.sleep(0.25)
        try:
            if requests.get(f"{BASE}/", timeout=1).status_code == 200:
                return srv
        except requests.RequestException:
            pass
    raise RuntimeError("server did not boot")


def seed(store, uid):
    """Seed one pending approval + one resolved, plus ref_id controls.

    Returns a dict keyed by label. The pending approval's id is attached as
    ref_id to the pending needs_you feed row; the resolved approval's id is
    attached to a second needs_you row; a third needs_you row carries no
    ref_id. This is exactly the state the UI keys on (a pending approval id
    carried by a needs_you row).
    """
    chat = store.assistant_chat(uid)
    aid_pending = store.approvals_create(
        uid, chat, "shell", "write", {"cmd": "echo hi"}, "run shell")
    aid_resolved = store.approvals_create(
        uid, chat, "shell", "write", {"cmd": "echo bye"}, "run shell")
    store.approvals_set(aid_resolved, "deny")

    ref_pending = store.feed_add(uid, "needs_you", "pending action",
                                 "needs a decision", important=True,
                                 ref_id=aid_pending)
    ref_resolved = store.feed_add(uid, "needs_you", "resolved action",
                                  "already decided", important=True,
                                  ref_id=aid_resolved)
    store.feed_add(uid, "needs_you", "no ref action",
                   "no approval target", important=True)
    return {
        "chat": chat, "aid_pending": aid_pending,
        "ref_pending": ref_pending["id"],
        "ref_resolved": ref_resolved["id"],
    }


def feed_row(pg, title):
    return pg.locator(f".feed-row:has-text('{title}')")


def decision_count(pg, title):
    """Decision controls on one card, excluding the card's own menu.

    gh #61 gave EVERY feed card a permanent ``⋯`` post-actions menu (the
    row-death path the schema never had). Counting bare ``button``
    descendants therefore conflates a decision control with a menu
    affordance and reports a resolved card as offering controls.
    Decision controls live in ``.feed-row__actions``; the menu is
    ``.feed__more``, pinned separately below.
    """
    return feed_row(pg, title).locator(".feed-row__actions button").count()


def menu_count(pg, title):
    """The gh #61 post-actions menu on one card (expected: exactly 1)."""
    return feed_row(pg, title).locator(".feed__more").count()


def open_feed(pg):
    pg.locator(".tab[data-tab='feed']").click()
    pg.wait_for_selector(".feed-row", timeout=8000)
    time.sleep(0.4)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-feedac-"))
    try:
        srv = boot_server(tmp)
        try:
            from server import db as dbmod
            store = dbmod.Store(str(tmp / "d.db"))
            s = requests.Session()
            r = s.post(f"{BASE}/api/register",
                       json={"email": EMAIL, "password": PASSWORD}, timeout=10)
            check("register", r.status_code == 201, r.text[:80])
            uid = store.get_user_by_email(EMAIL)["id"]
            drop_onboarding(store, uid)
            info = seed(store, uid)
            s.put(f"{BASE}/api/settings", json={
                "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
                "api_key": "sk", "model": "fake", "policy": "standard",
                "proactive": "all"}, timeout=10)
            cookie = s.cookies.get("tb_session")

            with sync_playwright() as p:
                browser = p.chromium.launch()
                pg = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
                pg.goto(BASE, wait_until="domcontentloaded")
                pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                            cookie)
                pg.goto(BASE, wait_until="networkidle")

                # --- Feed tab: pending row offers buttons, controls none ---
                open_feed(pg)
                check("feed renders 3 needs_you rows",
                      pg.locator(".feed-row").count() == 3,
                      f"count={pg.locator('.feed-row').count()}")

                check("pending row shows 2 decision buttons",
                      decision_count(pg, "pending action") == 2,
                      f"count={decision_count(pg, 'pending action')}")
                check("resolved row shows 0 decision buttons",
                      decision_count(pg, "resolved action") == 0,
                      f"count={decision_count(pg, 'resolved action')}")
                check("no-ref row shows 0 decision buttons",
                      decision_count(pg, "no ref action") == 0,
                      f"count={decision_count(pg, 'no ref action')}")
                # gh #61 G1: every card can die, so the menu is permanent
                # and independent of approval state.
                check("every needs_you card carries the post-actions menu",
                      all(menu_count(pg, t) == 1 for t in
                          ("pending action", "resolved action", "no ref action")),
                      f"menus={[menu_count(pg, t) for t in ('pending action', 'resolved action', 'no ref action')]}")
                deny_btn = feed_row(pg, "pending action").locator(
                    "button:has-text('Deny')")
                check("pending row has a Deny button",
                      deny_btn.count() == 1, f"count={deny_btn.count()}")
                allow_btn = feed_row(pg, "pending action").locator(
                    "button:has-text('Allow')")
                check("pending row has an Allow button",
                      allow_btn.count() == 1, f"count={allow_btn.count()}")

                # pending-buttons screenshot (gitignored shots/)
                SHOTS.mkdir(parents=True, exist_ok=True)
                pending_shot = SHOTS / "feed_pending_buttons.png"
                pg.screenshot(path=str(pending_shot))
                check("pixel: pending-buttons captured",
                      pending_shot.exists() and
                      pending_shot.stat().st_size > 0)

                # --- Click Deny on the pending row ---
                deny_btn.click()
                time.sleep(0.6)

                # --- Server-side resolution observable via /api/approvals ---
                by_id = {a["id"]: a for a in
                         s.get(f"{BASE}/api/approvals", timeout=10).json()}
                resolved = by_id.get(info["aid_pending"])
                check("click Deny resolved the approval server-side",
                      resolved is not None and
                      resolved.get("status") == "resolved",
                      f"approval={resolved}")
                check("denied decision recorded server-side",
                      resolved is not None and
                      resolved.get("decision") == "deny",
                      f"decision={resolved.get('decision') if resolved else 'n/a'}")

                # gh #61 G9 drift guard: deciding an approval anywhere
                # clears the Feed row that named it (resolve_approval ->
                # feed_mark_seen_ref, server/engine.py:487). The Deny
                # click above stopped propagation, so no row click
                # marked anything: the only path that could move this
                # row's seen_at is the resolution itself. Green by
                # design - the wiring predates this check - pinned
                # because no other test asserted the row-side effect.
                feed_now = s.get(f"{BASE}/api/feed", timeout=10).json()
                by_title = {it["title"]: it for it in feed_now["items"]}
                check("resolve clears the row naming the approval",
                      by_title["pending action"].get("seen_at") is not None,
                      f"seen_at={by_title['pending action'].get('seen_at')}")
                check("other rows keep unseen state (control)",
                      by_title["no ref action"].get("seen_at") is None,
                      f"seen_at={by_title['no ref action'].get('seen_at')}")
                check("unseen fell to the two still-open rows",
                      feed_now.get("unseen") == 2,
                      f"unseen={feed_now.get('unseen')}")

                # --- Second feed render shows no buttons ---
                # navigate away and back to force a fresh drawFeed, which
                # re-reads /api/approvals and no longer sees the pending id.
                pg.locator(".tab[data-tab='ideas']").click()
                open_feed(pg)
                check("second render: pending row no decision buttons",
                      decision_count(pg, "pending action") == 0,
                      f"count={decision_count(pg, 'pending action')}")
                # controls stable: still zero, menu still present
                check("second render: resolved row still 0 decision buttons",
                      decision_count(pg, "resolved action") == 0,
                      f"count={decision_count(pg, 'resolved action')}")
                check("second render: menu survives the resolve",
                      menu_count(pg, "pending action") == 1,
                      f"count={menu_count(pg, 'pending action')}")

                # resolved-state screenshot
                resolved_shot = SHOTS / "feed_resolved.png"
                pg.screenshot(path=str(resolved_shot))
                check("pixel: resolved state captured",
                      resolved_shot.exists() and
                      resolved_shot.stat().st_size > 0)

                # --- Existing behavior preserved: click marks seen ---
                # a needs_you row with no chat_id still marks seen on click.
                no_ref_row = feed_row(pg, "no ref action")
                no_ref_row.click()
                time.sleep(0.5)
                feed_items = s.get(f"{BASE}/api/feed", timeout=10).json()
                seen = sum(1 for it in feed_items["items"]
                           if it.get("seen_at"))
                check("feed: click marks seen (api)", seen >= 1,
                      f"seen={seen}")
                browser.close()
        finally:
            srv.terminate()
            try:
                srv.wait(timeout=10)
            except subprocess.TimeoutExpired:
                srv.kill()
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as exc:  # noqa: BLE001 - report and fail the suite
        check("suite ran", False, str(exc)[:160])
        return 1
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
