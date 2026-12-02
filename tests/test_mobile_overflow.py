"""gh #44 regression: a long unbreakable URL must not make .content
horizontally scrollable, and must not push bubbles outside the viewport.

Mechanism pinned (issue #44, measured 390x844): an autolinked URL is one
inline <a> token; no rule in the bubble chain sets min-width or participates
in min-content sizing, so `min-width:auto` on the flex-column bubbles locks
.bubble to the URL's 555px min-content despite max-width, and .content gets
scrollWidth 583 > clientWidth 390. User-role bubbles overflow LEFT
(measured left:-213px) instead: clipped, invisible content.

Fix pinned by the issue: min-width:0 + overflow-wrap:anywhere on the bubble
chain (anywhere feeds min-content sizing, break-word does not),
word-break:break-all on links, html/body overflow-x:clip as backstop.
Red pin = the computed-style contract, not geometry: the owner's repro
(583>390 at 390px Chromium) does NOT fire in the bundled Chromium, which
measured 6/6 PASS on the unfixed CSS (shipped break-word already wraps the
token in this engine; bubble 230px) — geometry stays the supplementary
guard while the style assertions fail without the fix in any engine.

Harness: TB_BASE suite (private coherent server per skill
troubadour-suite-target-coherence; the test itself starts the fake LLM on
TB_FAKE_PORT like tests/test_ideas_keepinplace.py). A 200-char URL is seeded
as BOTH roles through the real flow: user via WS user_message, assistant via
the fake LLM step content. Viewport 320px (below the 390px repro width).
The server's docker stub MUST answer `docker port` and serve /vnc.html on
that port (tests/test_lifecycle.py stub convention): with the bare exit-0
stub, manager.ensure waits out the 60 s _wait_ports timeout every turn
(engine.py:120 ensures each turn), which is slow-but-legal, not a defect.
Non-vacuity control: the assistant bubble must contain a linkified <a> and
both bubbles must exist — without them the width checks would pass vacuously
(they are asserted BEFORE the geometry checks and FAIL the run if absent).
"""
import asyncio
import json
import os
import subprocess
import sys
import time

import requests
from _boot import wait_up
import websockets
from playwright.sync_api import sync_playwright

from _tbbase import base  # noqa: E402
BASE = base()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8096"))

LONG_URL = "https://example.com/some/really/long/path/that/goes/on/forever/" \
           "and/ever/and/ever/again-with-even-more-segments-to-make-sure-" \
           "the-min-content-width-of-this-token-crushes-any-mobile-" \
           "viewport-we-are-not-even-close-yet/param=1"
assert len(LONG_URL) >= 200, len(LONG_URL)
VIEWPORT_W = 320

STEPS = [{"role": "assistant", "content": f"check {LONG_URL} param=1"}]

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail[:110]}]" if detail else ""))


def wait_for(pred, secs=15.0, step=0.3):
    end = time.time() + secs
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


def main():
    ts = int(time.time())
    env = dict(os.environ, FAKE_STEPS=json.dumps(STEPS))
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "scripts.fake_llm:app",
         "--port", str(FAKE_PORT), "--log-level", "warning"],
        cwd=ROOT, env=env)
    wait_up(FAKE_PORT)
    try:
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": f"mo44{ts}@x.io", "password": "pass-123"},
                   timeout=10)
        assert r.status_code == 201, r.text
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-44", "model": "fake", "policy": "standard"},
            timeout=10)
        chat = s.post(f"{BASE}/api/chats", json={"title": "MO44"},
                      timeout=10).json()
        cid = chat.get("id") or chat.get("chat_id")

        ws_url = (f"ws://{BASE.split('://', 1)[1]}/ws/chat/{cid}")
        hdr = {"Cookie": f"tb_session={s.cookies.get('tb_session')}"}

        async def seed():
            async with websockets.connect(ws_url, additional_headers=hdr) as ws:
                await ws.send(json.dumps({
                    "type": "user_message",
                    "text": f"here {LONG_URL} go"}))
                # Drain events until the assistant turn finished (the fake
                # LLM returns one assistant message; queue #24 unaffected).
                # 30 s budget: ~2 s with the lifecycle-style docker stub;
                # covers the full 60 s _wait_ports timeout otherwise? no -
                # then the stub is wrong, see docstring. Keep 30 s.
                deadline = time.time() + 30
                while time.time() < deadline:
                    try:
                        raw = await asyncio.wait_for(
                            ws.recv(), timeout=max(0.1, deadline - time.time()))
                    except asyncio.TimeoutError:
                        break
                    except websockets.exceptions.WebSocketException:
                        break
                    try:
                        ev = json.loads(raw)
                    except Exception:
                        continue
                    if ev.get("type") == "assistant_message":
                        return True
                return False

        if not asyncio.run(seed()):
            check("seed: assistant reply arrived", False, "no assistant_message event")
            return 1

        with sync_playwright() as p:
            b = p.chromium.launch()
            # Thread picking happens at desktop width: at 320px the
            # sidebar is off-viewport. The mobile geometry phase begins
            # with the resize after the non-vacuity controls.
            pg = b.new_context(bypass_csp=True, viewport={"width": 1280,
                                         "height": 800}).new_page()
            pg.goto(BASE, wait_until="domcontentloaded")
            pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                        s.cookies.get("tb_session"))
            pg.goto(BASE, wait_until="networkidle")
            if not pg.evaluate("state.paneOpen"):  # tb-pane persists (app.js:10)
                pg.click(".header__toggle")
            pg.locator(".thread__title:has-text('MO44')").first.click()

            ok = wait_for(lambda: pg.locator(".bubble--agent").count() >= 1)
            check("render: assistant bubble present", ok)
            if not ok:
                b.close()
                return 1
            link_n = pg.locator(".bubble--agent .b__body a").count()
            check("control: URL linkified (non-vacuity)", link_n >= 1,
                  f"a count={link_n}")
            user_n = pg.locator(".bubble--user").count()
            check("control: user bubble present (non-vacuity)", user_n >= 1)

            # Style contract phase: this is what fails red without the
            # #44 rules, in any engine (see docstring).
            styles = pg.evaluate("""() => {
              const g = (sel) => {
                const e = document.querySelector(sel);
                if (!e) return null;
                const s = getComputedStyle(e);
                return {ow: s.overflowWrap, mw: s.minWidth};
              };
              const a = document.querySelector('.bubble--agent .b__body a');
              return {
                bubble: g('.bubble'), body: g('.b__body'), p: g('.md__p'),
                link: a ? {wb: getComputedStyle(a).wordBreak} : null,
                htmlOx: getComputedStyle(document.documentElement).overflowX,
              };
            }""")
            for key, name in (("bubble", ".bubble"), ("body", ".b__body"),
                              ("p", ".md__p")):
                st = styles[key] or {}
                check(f"#44 {name} overflow-wrap:anywhere",
                      st.get("ow") == "anywhere", f"got={st.get('ow')}")
                check(f"#44 {name} min-width:0",
                      st.get("mw") == "0px", f"got={st.get('mw')}")
            check("#44 link word-break:break-all",
                  (styles["link"] or {}).get("wb") == "break-all",
                  f"got={(styles['link'] or {}).get('wb')}")
            check("#44 html overflow-x:clip backstop",
                  styles["htmlOx"] == "clip", f"got={styles['htmlOx']}")

            # Geometry phase: shrink to the mobile width under test.
            pg.set_viewport_size({"width": VIEWPORT_W, "height": 640})
            pg.wait_for_timeout(300)  # let the reflow settle

            # Geometry at 320px viewport (below the 390px repro width).
            geom = pg.evaluate("""() => {
              const c = document.querySelector('.content');
              const bs = [...document.querySelectorAll('.bubble')].map(b => {
                const r = b.getBoundingClientRect();
                return {left: r.left, right: r.right, w: r.width};
              });
              return {scrollW: c.scrollWidth, clientW: c.clientWidth,
                      bubbles: bs,
                      docScrollW: document.documentElement.scrollWidth,
                      vw: window.innerWidth};
            }""")
            check("#44 chat no horizontal overflow",
                  geom["scrollW"] <= geom["clientW"],
                  f"scrollW={geom['scrollW']} clientW={geom['clientW']}")
            check("#44 document no horizontal overflow",
                  geom["docScrollW"] <= geom["vw"],
                  f"docScrollW={geom['docScrollW']} vw={geom['vw']}")
            in_view = [b for b in geom["bubbles"]
                       if b["left"] >= -1 and b["right"] <= geom["vw"] + 1]
            check("#44 every bubble within viewport",
                  len(geom["bubbles"]) >= 2 and len(in_view) == len(geom["bubbles"]),
                  f"in={len(in_view)}/{len(geom['bubbles'])} {geom['bubbles'][:3]}")

            b.close()
    finally:
        proc.terminate()

    print(f"== #44: {sum(results)}/{len(results)} PASS")
    return 0 if all(results) and results else 1


if __name__ == "__main__":
    raise SystemExit(main())
