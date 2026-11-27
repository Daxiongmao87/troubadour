"""gh #61 G3/G6/G8 + G2-UI: the Feed card presentation pass.

Expected values, written before measuring anything (cite: gh #61):

1. G3 tile - every feed card leads with a ``div.feed-tile`` carrying a
   per-kind icon (an inline SVG; emoji rendered differently on every
   platform): work_done check, found search, alert alert, digest file,
   needs_you hand; a post takes a glyph from its subject / a stable hash
   of its title (web/feed.js feedGlyph), so its ``data-icon`` must be one
   of the post glyphs, not one fixed icon. Six seeded rows -> six tiles,
   each carrying exactly one <svg> and its own ``data-icon`` (measured
   per row, not counted in aggregate). Every tile also names a hue.
2. G8 chips - the word chip is gone from post/work_done/found/digest/
   alert: the glyph says it already. Exactly ONE ``.feed-kind`` element
   may exist and it must be the needs_you card's ``Needs you`` -
   actionable urgency deserves a word, a label of ``Found`` does not.
3. G2-UI heart - every card carries a ``button.feed-react``: ``♥`` on a
   liked row, ``♡`` on an unliked one. Clicking ♡ posts
   ``POST /api/feed/{id}/react {"kind":"like"}`` (server/routes.py:451),
   flips the glyph to ♥ in place, and GET /api/feed then reports that
   item ``liked: true``; clicking again flips back to ♡/false. The
   click must NOT fire the row's mark-seen/deep-link side effect: the
   clicked row keeps its unseen classes and the tab badge does not move.
4. G6 ghost - the post card's ``Discuss`` button carries ``btn--ghost``
   and NOT ``btn--primary``. This already landed in the #61 actions
   wave; it is pinned here as a drift guard, and that is why this
   check is green before the presentation edits and the rest are not.
5. Pixels - /tmp/tb61_feed_desktop.png at 1280x900 and
   /tmp/tb61_feed_mobile.png at 390x844; at 390 the page must not
   scroll sideways (scrollWidth <= 390).

Script-style like tests/test_feed_actions.py: PASS/FAIL lines, exit =
FAIL count. Boots its own server (docker PATH stub, scripted FakeLLM
inherited from the actions pattern) on TB_UI_PORT default 8948, its own
tmp DB; the real Feed store seeds the rows in-process, no LLM reply is
exercised.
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

UI_PORT = os.environ.get("TB_UI_PORT", "8948")
BASE = f"http://127.0.0.1:{UI_PORT}"
FAKE_PORT = int(UI_PORT) + 1
NOVNC_PORT = int(UI_PORT) + 2
EMAIL = f"feedpres{int(time.time())}@x.io"
PASSWORD = "feed-pres-pass-1"
RESULTS: list[tuple[str, bool, str]] = []

POST_GLYPHS = {"sparkle", "bulb", "target", "folder", "chat", "layers",
               "feed", "monitor", "settings"}
GLYPH = {"post": POST_GLYPHS, "work_done": "check", "found": "search",
         "alert": "alert", "digest": "file", "needs_you": "hand"}
SEED = [("post", "pres post", GLYPH["post"]),
        ("work_done", "pres work", GLYPH["work_done"]),
        ("found", "pres found", GLYPH["found"]),
        ("alert", "pres alert", GLYPH["alert"]),
        ("digest", "pres digest", GLYPH["digest"]),
        ("needs_you", "pres needs", GLYPH["needs_you"])]


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:150]}]" if detail else ""))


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
                                        "content": "ok"}}]}
        payload = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


def write_stub(tmp: Path) -> Path:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(exist_ok=True)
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


def boot_server(tmp: Path) -> subprocess.Popen:
    stub = write_stub(tmp)
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               STUB_LOG=str(tmp / "docker.log"),
               TROUBADOUR_PORT=UI_PORT,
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


def open_feed(pg) -> None:
    pg.locator(".tab[data-tab='feed']").click()
    pg.wait_for_selector(".feed-row", timeout=8000)
    time.sleep(0.4)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-feedpres-"))
    srv = None
    try:
        srv = boot_server(tmp)
        from server import db as dbmod
        store = dbmod.Store(str(tmp / "d.db"))
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": EMAIL, "password": PASSWORD}, timeout=10)
        check("register", r.status_code == 201, r.text[:80])
        uid = store.get_user_by_email(EMAIL)["id"]
        drop_onboarding(store, uid)
        ids = {}
        for kind, title, _g in SEED:
            body = ("**bold claim**\n\n- first bullet\n- second bullet"
                    if kind == "post" else f"body of {title}")
            row = store.feed_add(uid, kind, title, body,
                                 actionable=(kind == "post"))
            ids[kind] = row["id"]
        store.feed_react(uid, ids["found"], "like")

        with sync_playwright() as p:
            browser = p.chromium.launch()
            pg = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
            pg.goto(BASE, wait_until="domcontentloaded")
            cookie = s.cookies.get("tb_session")
            pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                        cookie)
            pg.goto(BASE, wait_until="networkidle")
            open_feed(pg)

            tiles = pg.locator(".feed-tile")
            check("G3 one tile per card (6 seeded)", tiles.count() == 6,
                  f"count={tiles.count()}")
            glyphs = {kind: pg.locator(
                f".feed-row:has-text('{title}') .feed-tile")
                for kind, title, _g in SEED}
            bad = [kind for kind, title, g in SEED
                   if glyphs[kind].count() != 1
                   or glyphs[kind].get_attribute("data-icon") not in
                   (g if isinstance(g, set) else {g})
                   or glyphs[kind].get_attribute("data-tone") is None
                   or glyphs[kind].locator("svg").count() != 1]
            check("G3 each card's tile carries its kind icon", not bad,
                  f"wrong={bad}")

            chips = pg.locator(".feed-kind")
            chip_texts = [chips.nth(k).text_content() or ""
                          for k in range(chips.count())]
            check("G8 exactly one kind chip remains", chips.count() == 1,
                  f"texts={chip_texts}")
            check("G8 the survivor is the needs_you word",
                  chip_texts == ["Needs you"], f"texts={chip_texts}")

            react = pg.locator(".feed-react")
            check("G2-UI one heart per card", react.count() == 6,
                  f"count={react.count()}")
            liked_txt = (pg.locator(
                ".feed-row:has-text('pres found') .feed-react")
                .text_content() or "").strip()
            unliked_txt = (pg.locator(
                ".feed-row:has-text('pres alert') .feed-react")
                .text_content() or "").strip()
            check("G2-UI liked row shows a filled heart", liked_txt == "♥",
                  f"text={liked_txt!r}")
            check("G2-UI unliked row shows an outline heart",
                  unliked_txt == "♡", f"text={unliked_txt!r}")

            badge_sel = "[data-tab='feed'] .tab__badge"
            badge_before = pg.locator(badge_sel).text_content() or ""
            alert_row = pg.locator(".feed-row:has-text('pres alert')")
            alert_row.locator(".feed-react").click()
            time.sleep(0.5)
            txt_after = (alert_row.locator(".feed-react")
                         .text_content() or "").strip()
            api_state = next((it.get("liked") for it in
                              s.get(f"{BASE}/api/feed", timeout=10
                                    ).json()["items"]
                              if it["id"] == ids["alert"]), None)
            check("G2-UI click fills the heart in place", txt_after == "♥",
                  f"text={txt_after!r}")
            check("G2-UI click wrote the like server-side",
                  api_state is True, f"liked={api_state}")
            check("G2-UI heart click left the row unseen",
                  alert_row.locator(".feed-row--unseen").count() >= 1
                  or "unseen" in (alert_row.get_attribute("class") or ""),
                  f"cls={(alert_row.get_attribute('class') or '')[:80]}")
            check("G2-UI heart click left the badge untouched",
                  (pg.locator(badge_sel).text_content() or "")
                  == badge_before,
                  f"before={badge_before!r} "
                  f"after={pg.locator(badge_sel).text_content()!r}")
            check("G2-UI heart click stayed on the Feed tab",
                  pg.locator(".feed-row").count() >= 6,
                  f"rows={pg.locator('.feed-row').count()}")

            alert_row.locator(".feed-react").click()
            time.sleep(0.5)
            txt_off = (alert_row.locator(".feed-react")
                       .text_content() or "").strip()
            api_off = next((it.get("liked") for it in
                            s.get(f"{BASE}/api/feed", timeout=10
                                  ).json()["items"]
                            if it["id"] == ids["alert"]), None)
            check("G2-UI second click clears heart and server state",
                  txt_off == "♡" and api_off is False,
                  f"text={txt_off!r} liked={api_off}")

            disc = pg.locator(
                ".feed-row:has-text('pres post') "
                ".feed-row__actions button:has-text('Discuss')")
            dcls = disc.get_attribute("class") or ""
            check("G6 Discuss is ghost, not primary (drift guard)",
                  "btn--ghost" in dcls and "btn--primary" not in dcls,
                  f"class={dcls}")

            # G4 drift guard (green by design - the renderMarkdown
            # body landed with the earlier #61 wave and no test
            # pinned it): the post card's markdown body must render,
            # not print. Literal asterisks on the nightly digest was
            # the defect G4 named.
            md = pg.locator(".feed-row:has-text('pres post') .feed-body")
            check("G4 feed body renders markdown (drift guard)",
                  md.locator("strong").count() == 1
                  and md.locator("li").count() == 2,
                  f"strong={md.locator('strong').count()} "
                  f"li={md.locator('li').count()}")

            Path("/tmp/tb61_feed_desktop.png").parent.mkdir(
                parents=True, exist_ok=True)
            pg.screenshot(path="/tmp/tb61_feed_desktop.png")
            check("desktop capture written",
                  Path("/tmp/tb61_feed_desktop.png").stat().st_size > 0)

            mob = browser.new_page(bypass_csp=True, viewport={"width": 390, "height": 844})
            mob.goto(BASE, wait_until="domcontentloaded")
            mob.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                         cookie)
            mob.goto(BASE, wait_until="networkidle")
            open_feed(mob)
            sw = mob.evaluate(
                "document.documentElement.scrollWidth")
            mob.screenshot(path="/tmp/tb61_feed_mobile.png")
            check("mobile: no horizontal overflow at 390", sw <= 390,
                  f"scrollWidth={sw}")
            check("mobile capture written",
                  Path("/tmp/tb61_feed_mobile.png").stat().st_size > 0)
            browser.close()
    except Exception as exc:  # noqa: BLE001 - report, never fake-pass
        check("suite ran without crashing", False, repr(exc))
    finally:
        if srv:
            srv.terminate()
        shutil.rmtree(tmp, ignore_errors=True)

    fails = sum(1 for _n, ok, _d in RESULTS if not ok)
    print(f"\n{len(RESULTS) - fails}/{len(RESULTS)} checks passed")
    return fails


if __name__ == "__main__":
    sys.exit(main())
