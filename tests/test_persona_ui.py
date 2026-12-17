"""gh #48 pixel suite: first-login persona flow in the real UI, 8954.

Drives the shipped surfaces the acceptance names:
1. Fresh account + configured LLM: opening the chat sends the greeting;
   the reply renders as an assistant bubble, the engine prompt as a
   slim system row - NEVER a .bubble--user (#42 guard).
2. Header slot shows the agent (name + status), not the user's email
   initial; the sidebar anchor row carries the place-name gh #64 gave
   it (server/db.ANCHOR_TITLE) and no rename/delete affordances.
3. After the persona is set (name + SOUL), reload: the header shows the
   name while the anchor keeps its place-name (gh #63: the row names a
   place, not a persona), and /api/me says not fresh (no re-greeting).
4. Activity panel: titled "{name} — today" with an Approved
   permissions section listing allowed tools.
5. ＋ New chat creates a side chat inside the collapsible "Side chats"
   section; the anchor stays first; overflow delta 0 at 375.

Screenshots under /tmp/tb48-*.png (ephemeral evidence). Script-style:
PASS/FAIL per check, exit = FAIL count.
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
from _ui import new_chat
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "8954")
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8957"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8955"))
BASE = f"http://127.0.0.1:{PORT}"
EMAIL = f"pui48{int(time.time())}@x.io"
PASSWORD = "persona-pass-1"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:160]}]" if detail else ""))


def safe(name: str, fn) -> None:
    try:
        ok, detail = fn()
    except Exception as exc:  # noqa: BLE001
        ok, detail = False, repr(exc)[:180]
    check(name, ok, detail)


class OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class FakeLLM(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
        out = {"choices": [{"message": {"role": "assistant",
                                        "content": "hello there"}}]}
        payload = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


def write_stub(tmp: Path):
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


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-pui48-"))
    stub = write_stub(tmp)
    db_path = tmp / "t.db"
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(db_path),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_SUBAGENT_ENABLED="false")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeLLM)
    novnc = ThreadingHTTPServer(("127.0.0.1", NOVNC_PORT), OkHandler)
    for h in (fake, novnc):
        threading.Thread(target=h.serve_forever, daemon=True).start()
    try:
        from scripts.release_smoke import STARTUP_POLL_S, STARTUP_WINDOW_S
        started = time.monotonic()
        while srv.poll() is None and time.monotonic() - started < STARTUP_WINDOW_S:
            try:
                if requests.get(f"{BASE}/", timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(STARTUP_POLL_S)
        else:
            check("server boot", False,
                  f"elapsed={time.monotonic() - started:.2f}s rc={srv.poll()}")
            return 1

        # Inside main(), after the TROUBADOUR_* env exists: server.config
        # resolves the memory root at import time, so a module-level import
        # would leave this process pointed at the default path while the
        # server subprocess reads the suite's tmp root.
        from server.db import ANCHOR_TITLE, Store

        store = Store(str(db_path))
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": EMAIL, "password": PASSWORD}, timeout=10)
        check("register", r.status_code == 201, r.text[:80])
        uid = store.get_user_by_email(EMAIL)["id"]
        store.settings_put(uid, {"base_url":
                                 f"http://127.0.0.1:{FAKE_PORT}/v1",
                                 "api_key": "sk", "model": "fake"})
        cookie = s.cookies.get("tb_session")

        with sync_playwright() as p:
            br = p.chromium.launch()
            pg = br.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
            pg.goto(BASE, wait_until="domcontentloaded")
            pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                        cookie)
            pg.goto(BASE, wait_until="networkidle")
            pg.wait_for_timeout(800)

            # 1. greeting fired by boot, rendered agent-side
            try:
                pg.wait_for_selector(".bubble--agent:has-text('hello "
                                     "there')", timeout=15000)
                greeted = True
            except Exception:  # noqa: BLE001
                greeted = False
            check("greeting renders as assistant bubble", greeted)
            n_sys = pg.locator(
                ".bubble--system:has-text('First meeting')").count()
            check("engine greeting is a slim system row", n_sys >= 1,
                  f"count={n_sys}")
            n_user = pg.evaluate(
                "() => [...document.querySelectorAll('.bubble--user')]"
                ".filter(b => b.textContent.includes('persona interview'))"
                ".length")
            check("#42: greeting prompt never a user bubble", n_user == 0,
                  f"count={n_user}")
            pg.screenshot(path="/tmp/tb48-fresh.png")

            # 2. header + sidebar carry the pre-persona identity
            def c_header_default():
                txt = pg.locator(".avatar__name").text_content() or ""
                return txt == "Assistant", txt
            safe("header shows 'Assistant' before persona", c_header_default)

            def c_anchor_default():
                rows = pg.locator(".sidebar .thread")
                first = rows.nth(0)
                txt = first.locator(".thread__title").text_content() or ""
                dels = first.locator(".thread__del").count()
                return txt == ANCHOR_TITLE and dels == 0, f"{txt} dels={dels}"
            safe("anchor row labeled, no rename/delete buttons",
                 c_anchor_default)

            # 3. persona set -> reload -> name everywhere, no re-greet
            aid = store.assistant_chat(uid)
            store.set_agent_name(uid, "Veda")
            r = s.put(f"{BASE}/api/memory/SOUL",
                      json={"text": "calm and direct\n"}, timeout=10)
            assert r.status_code == 200, r.text[:80]
            arow = store.approvals_create(uid, aid, "shell", "write",
                                          {"command": "ls"}, "test seed")
            store.approvals_set(arow, "always")
            pg.reload(wait_until="networkidle")
            pg.wait_for_timeout(600)

            def c_header_named():
                txt = pg.locator(".avatar__name").text_content() or ""
                return txt == "Veda", txt
            safe("header shows the agent name after persona",
                 c_header_named)

            def c_anchor_place():
                first = pg.locator(".sidebar .thread").nth(0)
                txt = first.locator(".thread__title").text_content() or ""
                # gh #63: the anchor row names a place, not a persona, so
                # the name lives in the header alone (the check above pins
                # it there). This row keeps ANCHOR_TITLE across the persona.
                return txt == ANCHOR_TITLE, txt
            safe("sidebar anchor keeps its place-name after the persona",
                 c_anchor_place)

            def c_no_regreet():
                me = s.get(f"{BASE}/api/me", timeout=10).json()
                first = pg.locator(".bubble--agent:has-text('hello "
                                   "there')").count()
                return me.get("fresh") is False and first == 1, \
                    f"fresh={me.get('fresh')} bubbles={first}"
            safe("no re-greeting after persona (fresh=false, one bubble)",
                 c_no_regreet)

            # 4. activity panel = agent profile
            pg.locator(".avatar").click()
            pg.wait_for_timeout(500)
            def c_panel():
                t = pg.locator(".panel__head h3").text_content() or ""
                grp = pg.locator(".panel__group-title:has-text("
                                 "'Approved permissions')").count()
                tool = pg.locator(".panel__text:has-text('shell')").count()
                return (t == "Veda — today" and grp >= 1 and tool >= 1), \
                    f"{t!r} grp={grp} tool={tool}"
            safe("activity panel: '{name} — today' + approved tools",
                 c_panel)
            pg.screenshot(path="/tmp/tb48-panel.png")
            pg.locator(".panel__head .pane__close").click()

            # 5. New chat -> side section, anchor stays first
            new_chat(pg)
            pg.wait_for_timeout(600)
            def c_side_section():
                head = pg.locator(".thread-group:has-text('Side chats')") \
                    .text_content() or ""
                anchor_first = (pg.locator(".sidebar .thread").nth(0)
                                .locator(".thread__title").text_content()
                                or "")
                return "Side chats" in head and anchor_first == ANCHOR_TITLE, \
                    f"{head!r} first={anchor_first!r}"
            safe("New chat lands in the Side chats section, anchor first",
                 c_side_section)
            pg.screenshot(path="/tmp/tb48-desktop.png")
            pg.close()

            mob = br.new_page(bypass_csp=True, viewport={"width": 375, "height": 720})
            mob.goto(BASE, wait_until="domcontentloaded")
            mob.evaluate(
                "c => document.cookie='tb_session='+c+'; path=/'", cookie)
            mob.goto(BASE, wait_until="networkidle")
            mob.wait_for_timeout(800)

            def c_mobile():
                delta = mob.evaluate(
                    "() => document.documentElement.scrollWidth"
                    " - document.documentElement.clientWidth")
                return abs(delta) <= 1, f"delta={delta}"
            safe("mobile 375: horizontal overflow delta 0", c_mobile)
            mob.screenshot(path="/tmp/tb48-mobile.png")
            br.close()

        return sum(1 for _, ok, _ in RESULTS if not ok)
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
            srv.wait()
        fake.shutdown()
        novnc.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    fails = main()
    print(f"TOTAL {len(RESULTS)} FAIL {fails}")
    sys.exit(fails)
