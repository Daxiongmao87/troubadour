"""Regression test for #242: Settings scroll-margin-top on phone and tablet widths
keeps keyboard-focused controls clear of sticky `.settings-nav` (WCAG 2.2 SC 2.4.11).

Expected values, written before running:
1. On mobile (`375x812`, light & dark), scrolling past `#cron-add` and calling
   `focusAndReveal(btn)` (`scrollIntoView({ block: 'nearest' })`) lands the
   focused button completely below sticky `.settings-nav` (`rect.top >= nav.bottom`)
   with `document.elementFromPoint` hitting `#cron-add`.
2. On mobile (`375x812`, light & dark), stepping upward with `Shift+Tab` from
   `#settings-proactive` back into `#settings-agent` keeps every focused
   control inside `.settings-body` completely below `.settings-nav` and
   unobscured by `.settings-nav`.
3. Clicking a section in `.settings-nav` still reveals its heading below
   `.settings-nav`; desktop (`1280x800`, light & dark) layout is unaffected.
4. Zero horizontal overflow and zero page errors across all 4 combos.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None

PROBE_ACTIVE_JS = """() => {
  const a = document.activeElement;
  const nav = document.querySelector('.settings-nav');
  const r = a ? a.getBoundingClientRect() : null;
  const nr = nav ? nav.getBoundingClientRect() : null;
  const cx = r ? r.left + r.width / 2 : -1;
  const cy = r ? r.top + r.height / 2 : -1;
  const hit = r ? document.elementFromPoint(cx, cy) : null;
  const hitNav = !!(hit && hit.closest && hit.closest('.settings-nav'));
  const hitSelf = !!(hit && a && (hit === a || a.contains(hit) || hit.contains(a)));
  return {
    tag: a ? a.tagName : null,
    id: a ? a.id : '',
    text: a ? (a.textContent || a.getAttribute('aria-label') || '').trim().slice(0, 40) : '',
    inBody: !!(a && a.closest && a.closest('.settings-body')),
    rect: r ? { top: Math.round(r.top), bottom: Math.round(r.bottom), h: Math.round(r.height) } : null,
    navBottom: nr ? Math.round(nr.bottom) : null,
    hitSelf,
    hitNav,
    hitCls: hit ? String(hit.className || hit.tagName) : null,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def check(name: str, ok: bool, detail="") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def shot(page, tag: str, width: int, dark: bool) -> None:
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{tag}-{width}-{'dark' if dark else 'light'}.png"))


def seed(store, uid, anchor):
    store.claim_greeting(uid)
    store.events_append(anchor, "assistant_message", {"text": "Ready."})


def run_combo(browser, env: Env, width: int, height: int, dark: bool) -> None:
    theme = "dark" if dark else "light"
    label = f"{width}x{height} {theme}"
    mobile = width < 768
    # The horizontal sticky .settings-nav applies below 1024px (phone and tablet).
    sticky_nav = width < 1024
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=mobile, bypass_csp=True, service_workers="block",
        color_scheme=theme,
    )
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=20000)
    page.evaluate("nav('settings')")
    page.wait_for_selector("#cron-add", timeout=15000)
    page.wait_for_selector("#settings-proactive select", timeout=15000)
    page.wait_for_timeout(300)

    if sticky_nav:
        # 1. Scroll past #cron-add so it sits above the scrollport, then reveal via nearest.
        page.evaluate("""() => {
            const sc = document.querySelector('.content');
            const btn = document.querySelector('#cron-add');
            const r = btn.getBoundingClientRect();
            const sr = sc.getBoundingClientRect();
            sc.scrollTop += (r.top - sr.top) + 140;
            btn.focus({ preventScroll: true });
            btn.scrollIntoView({ block: 'nearest', inline: 'nearest' });
        }""")
        page.wait_for_timeout(150)
        near = page.evaluate(PROBE_ACTIVE_JS)
        check(f"1. [{label}] nearest scrollIntoView on #cron-add clears sticky .settings-nav",
              near["id"] == "cron-add"
              and near["rect"]["top"] >= near["navBottom"] - 1
              and near["hitSelf"] and not near["hitNav"],
              near)
        shot(page, "nearest-reveal", width, dark)

        # 2. Scroll to Proactive select so controls above sit off-screen, then Shift+Tab upward.
        page.evaluate("""() => {
            const sc = document.querySelector('.content');
            const sel = document.querySelector('#settings-proactive select');
            const r = sel.getBoundingClientRect();
            const sr = sc.getBoundingClientRect();
            sc.scrollTop += (r.top - sr.top) - 110;
            sel.focus({ preventScroll: true });
        }""")
        page.wait_for_timeout(150)
        obscured: list[dict] = []
        checked_steps = 0
        for step in range(10):
            page.keyboard.press("Shift+Tab")
            page.wait_for_timeout(80)
            st = page.evaluate(PROBE_ACTIVE_JS)
            if not st["inBody"] or not st["rect"] or st["rect"]["h"] == 0:
                continue
            checked_steps += 1
            if st["rect"]["top"] < st["navBottom"] - 1 or st["hitNav"] or not st["hitSelf"]:
                obscured.append({"step": step, **st})
        shot(page, "shift-tab", width, dark)
        check(f"2. [{label}] Shift+Tab upward in .settings-body clears sticky .settings-nav ({checked_steps} steps)",
              checked_steps >= 4 and not obscured, obscured[:2] or f"steps={checked_steps}")

        # 3. Rail jump to Proactive keeps heading below sticky .settings-nav.
        page.locator(".settings-nav button", has_text="Proactive").click()
        page.wait_for_timeout(200)
        rail_jump = page.evaluate("""() => {
            const h = document.querySelector('#settings-proactive h2');
            const nav = document.querySelector('.settings-nav');
            const hr = h.getBoundingClientRect(), nr = nav.getBoundingClientRect();
            return { hTop: Math.round(hr.top), navBottom: Math.round(nr.bottom),
                     overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth };
        }""")
        check(f"3. [{label}] rail jump lands heading below sticky .settings-nav",
              rail_jump["hTop"] >= rail_jump["navBottom"] - 1, rail_jump)
        check(f"4. [{label}] no horizontal overflow", rail_jump["overflow"] <= 0, rail_jump["overflow"])
    else:
        # Desktop sanity: rail stays left column, unaffected scroll-padding, zero overflow.
        desk = page.evaluate("""() => {
            const sc = document.querySelector('.content');
            const nav = document.querySelector('.settings-nav');
            const body = document.querySelector('.settings-body');
            const nr = nav.getBoundingClientRect(), br = body.getBoundingClientRect();
            return {
                leftRail: nr.right <= br.left + 2,
                scrollPaddingTop: getComputedStyle(sc).scrollPaddingTop,
                overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            };
        }""")
        check(f"1. [{label}] desktop Settings rail stays left column and scroll-padding untouched",
              desk["leftRail"] and desk["scrollPaddingTop"] in ("auto", "0px"), desk)
        check(f"2. [{label}] no horizontal overflow", desk["overflow"] <= 0, desk["overflow"])

    check(f"5. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


def main() -> int:
    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, height, dark in (
                (375, 812, False), (375, 812, True), (820, 1180, False),
                (1280, 800, False), (1280, 800, True),
            ):
                try:
                    run_combo(browser, env, width, height, dark)
                except Exception as e:
                    check(f"run [{width}x{height} {'dark' if dark else 'light'}] completed",
                          False, str(e).splitlines()[0])
            browser.close()
    finally:
        env.stop()
    failed = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    if SHOTS is not None:
        print("shots in", SHOTS)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
