"""J05-E02 reports a feed that never renders instead of raising (#283).

Runs the edge against a static page that has the sidebar and the Feed tab but
no ``.feed-row--unseen`` row: the bounded wait times out, and the edge must
still return a failing verdict whose detail names what is missing. Needs a
browser, no app server.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from playwright.sync_api import sync_playwright  # noqa: E402

import journey_kit  # noqa: E402
import test_journeys_views  # noqa: E402,F401  (registers the edges)

PAGE = "<div class=sidebar></div><button class=tab data-tab=feed>Feed</button><main id=feed></main>"
RESULTS: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail}]" if detail else ""))


class Ctx:
    """The two things j05_e02 uses: page() and shot()."""

    def __init__(self, browser, html: str):
        self.browser, self.html = browser, html

    def page(self):
        pg = self.browser.new_page()
        pg.set_content(self.html)
        return pg

    def shot(self, pg, note: str = "") -> str:
        return ""


def run_edge(browser, html: str):
    fn = next(f for (eid, _vps, f) in journey_kit.REGISTRY if eid == "J05-E02")
    return fn(Ctx(browser, html))


def main() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            try:
                ok, detail = run_edge(browser, PAGE)
                m = json.loads(detail)
                check("a feed with no unseen row fails the edge instead of raising",
                      ok is False and m.get("unseen") == 0 and m.get("note") == "no .feed-row--unseen row", detail)
            except Exception as exc:  # the regression this test guards
                check("a feed with no unseen row fails the edge instead of raising", False, repr(exc)[:200])
            row = "<div class='feed-row--unseen'><span class=unread-marker style='font-size:0;width:8px;height:8px;display:inline-block'></span></div>"
            ok, detail = run_edge(browser, PAGE.replace("<main id=feed></main>", f"<main>{row}</main>"))
            check("an unseen row with a dot marker still passes", ok is True, detail)
            ok, detail = run_edge(browser, PAGE.replace("<main id=feed></main>", "<main><div class='feed-row--unseen'></div></main>"))
            check("an unseen row without a marker reports the marker note",
                  ok is False and "no marker" in detail, detail)
        finally:
            browser.close()
    print(f"TOTAL {len(RESULTS)} FAIL {RESULTS.count(False)}")
    return 1 if False in RESULTS else 0


if __name__ == "__main__":
    sys.exit(main())
