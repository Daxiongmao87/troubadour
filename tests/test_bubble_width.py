"""gh #54 regression: a fenced code block must not blow the bubble open.

Baseline measured live at 4d7d002 (issue table): at 420px the fenced case
panned .chat__scroll 583px (scroller 396/979); at 900px pan=503
(476/979). The fix (.bubble > .b__body { max-width: 100% }) must give:
pre.codeblock inside its .bubble rect +-1px, scroller scrollWidth <=
clientWidth + 1, and the pre SCROLLING INTERNALLY (post-fix live
measure 923/283) - clipped and scrollable, never truncated. Plain prose
is the over-clamp control: its bubble stays >= 240px wide (measured 317
at 420) and needs no h-scroll; an over-aggressive clamp fails it.

The scrollLeft pins defend the next overflow (optional hardening in the
issue): a synthetic wide child of .chat__inner re-creates pan even after
the CSS fix; the Jump-to-latest pill click must reset .chat__scroll
scrollLeft to 0. The pan stick-proof (check 9) is the vacuity control:
without a real pan, check 10 passes for the wrong reason.

Script-style like test_render.py: handleEvent() is the production
entry; one case per fresh page load (issue method - accumulation made
earlier probes unreliable). PASS/FAIL lines, TOTAL, exit non-zero on
any FAIL. Needs the live server ($TB_BASE, default 127.0.0.1:8123).
"""
from __future__ import annotations

import sys
import time

import requests
from _ui import new_chat
from playwright.sync_api import sync_playwright

from _tbbase import base  # noqa: E402
BASE = base()
TS = int(time.time())
RESULTS: list[tuple[str, bool, str]] = []

LONG_LINE = "VALUE = '" + "A" * 180 + "'"
FENCED = "Notes:\n\n```python\n" + LONG_LINE + "\n```\n"
PROSE = ("The quick brown fox jumps over the lazy dog while the keeper "
         "counted every fence post along the ridge and wrote the tally "
         "down in ink.")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), str(detail)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def inject(page, chat_id: int, seq: int, text: str) -> None:
    """Draw one assistant_message through the app's own event entry."""
    page.evaluate(
        """([cid, s, t]) => { handleEvent({ chat_id: cid, seq: s,
            type: 'assistant_message', payload: { text: t },
            created_at: Date.now() / 1000 }); }""",
        [chat_id, seq, text])


def login_case(browser, viewport: int):
    """Fresh page, signed in, new chat, at the target viewport."""
    page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 800})
    page.goto(BASE, wait_until="domcontentloaded")
    page.evaluate(
        "c => document.cookie = 'tb_session=' + c + '; path=/'", COOKIE)
    page.goto(BASE, wait_until="networkidle")
    page.wait_for_selector(".sidebar__new", timeout=5000)
    before = page.evaluate("state.chatId")
    new_chat(page)
    # The new-chat handler is async (POST /api/chats, await loadChats,
    # draw); .composer__hint can be satisfied by the PREVIOUS draw, so
    # wait on the app's own switch signal instead (fixture-race fix
    # found on the red run: page 3 injected into the old chat and drew
    # nothing - the _pre_present guard caught it).
    page.wait_for_function("b => state.chatId && state.chatId !== b",
                           arg=before, timeout=5000)
    page.wait_for_selector(".chat__scroll", timeout=5000)
    chat_id = page.evaluate("state.chatId")
    page.set_viewport_size({"width": viewport, "height": 760})
    page.wait_for_timeout(250)
    return page, chat_id


def measure_fenced(page, label: str) -> None:
    pre = page.evaluate(
        """() => { const p = document.querySelector('pre.codeblock');
                   if (!p) return null;
                   const b = p.closest('.bubble');
                   const sc = document.querySelector('.chat__scroll');
                   const pr = p.getBoundingClientRect();
                   const br = b.getBoundingClientRect();
                   return { pr: [pr.left, pr.right], br: [br.left, br.right],
                            scw: sc.scrollWidth, ccw: sc.clientWidth,
                            ps: p.scrollWidth, pc: p.clientWidth }; }""")
    check(f"{label}_pre_present", pre is not None,
          "fixture must produce pre.codeblock or it pins nothing")
    if not pre:
        check(f"{label}_pre_inside_bubble", False, "no pre")
        check(f"{label}_scroller_no_hscroll", False, "no pre")
        check(f"{label}_pre_scrolls_internally", False, "no pre")
        return
    inside = pre["pr"][0] >= pre["br"][0] - 1 and pre["pr"][1] <= pre["br"][1] + 1
    check(f"{label}_pre_inside_bubble", inside,
          f"pre={pre['pr'][0]:.0f}..{pre['pr'][1]:.0f} "
          f"bubble={pre['br'][0]:.0f}..{pre['br'][1]:.0f}")
    check(f"{label}_scroller_no_hscroll", pre["scw"] <= pre["ccw"] + 1,
          f"scroller={pre['ccw']}/{pre['scw']}")
    check(f"{label}_pre_scrolls_internally", pre["ps"] > pre["pc"],
          f"pre scroll/client={pre['ps']}/{pre['pc']}")


def main() -> None:
    global COOKIE
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": f"bwidth{TS}@x.io", "password": "pass-123"},
               timeout=10)
    assert r.status_code == 201, r.text
    COOKIE = s.cookies.get("tb_session")

    with sync_playwright() as p:
        browser = p.chromium.launch()

        # 1. fenced @ 420 - the defect case.
        pg, cid = login_case(browser, 420)
        inject(pg, cid, 11, FENCED)
        pg.wait_for_timeout(300)
        measure_fenced(pg, "fence420")
        pg.close()

        # 2. prose control at 420 - an over-aggressive clamp fails this.
        pg, cid = login_case(browser, 420)
        inject(pg, cid, 12, PROSE)
        pg.wait_for_timeout(300)
        pw = pg.evaluate(
            """() => { const b = document.querySelector('.bubble');
                       const sc = document.querySelector('.chat__scroll');
                       return { w: b.getBoundingClientRect().width,
                                scw: sc.scrollWidth, ccw: sc.clientWidth }; }""")
        check("prose420_bubble_width_sane", pw["w"] >= 240,
              f"bubble={pw['w']:.0f}px (live 317; clamp-to-50% ~158 fails)")
        check("prose420_scroller_no_hscroll", pw["scw"] <= pw["ccw"] + 1,
              f"scroller={pw['ccw']}/{pw['scw']}")
        pg.close()

        # 3. fenced at 900 - the escape is viewport-wide, not mobile-only.
        pg, cid = login_case(browser, 900)
        inject(pg, cid, 13, FENCED)
        pg.wait_for_timeout(300)
        pre = pg.evaluate(
            """() => { const p = document.querySelector('pre.codeblock');
                       if (!p) return null;
                       const br = p.closest('.bubble').getBoundingClientRect();
                       const pr = p.getBoundingClientRect();
                       const sc = document.querySelector('.chat__scroll');
                       return { pl: pr.left, pr: pr.right, bl: br.left,
                                br: br.right, scw: sc.scrollWidth,
                                ccw: sc.clientWidth }; }""")
        check("fence900_pre_present", pre is not None, "fixture guard")
        if pre:
            check("fence900_pre_inside_bubble",
                  pre["pl"] >= pre["bl"] - 1 and pre["pr"] <= pre["br"] + 1,
                  f"pre={pre['pl']:.0f}..{pre['pr']:.0f} "
                  f"bubble={pre['bl']:.0f}..{pre['br']:.0f}")
            check("fence900_scroller_no_hscroll",
                  pre["scw"] <= pre["ccw"] + 1,
                  f"scroller={pre['ccw']}/{pre['scw']}")
        else:
            check("fence900_pre_inside_bubble", False, "no pre")
            check("fence900_scroller_no_hscroll", False, "no pre")
        pg.close()

        # 4. scrollLeft hardening: pill click resets the pan. A synthetic
        # wide child keeps pan available no matter how the CSS behaves.
        pg, cid = login_case(browser, 420)
        for i in range(40):
            inject(pg, cid, 100 + i, f"filler {i} to make the chat tall")
        pg.evaluate("document.querySelector('.content').scrollTop = 0")
        inject(pg, cid, 200, "new while away")
        pg.wait_for_selector(".newmsg:not([hidden])", timeout=5000)
        pg.evaluate(
            """() => { const inner = document.querySelector('.chat__inner');
                       const d = document.createElement('div');
                       d.style.width = '2000px'; d.style.height = '4px';
                       inner.appendChild(d);
                       const sc = document.querySelector('.chat__scroll');
                       sc.scrollLeft = 200; }""")
        stuck = pg.evaluate(
            "document.querySelector('.chat__scroll').scrollLeft")
        check("pan_established", stuck == 200,
              f"scrollLeft={stuck} (vacuity control for the reset check)")
        pg.click(".newmsg")
        pg.wait_for_timeout(150)
        after = pg.evaluate(
            "document.querySelector('.chat__scroll').scrollLeft")
        check("pill_click_resets_scrollleft", after == 0,
              f"scrollLeft after pill click={after}")
        pg.close()

        browser.close()

    bad = [r for r in RESULTS if not r[1]]
    print(f"TOTAL {len(RESULTS)} FAIL {len(bad)}")
    sys.exit(1 if bad else 0)


COOKIE: str | None = None

if __name__ == "__main__":
    main()
