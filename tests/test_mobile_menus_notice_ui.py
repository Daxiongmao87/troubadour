"""Regression test for #235: mobile 44px menu & header update targets + defined notice accent token.

Expected values, written before implementing the fix:
- Mobile 375x812 and 320x568 (light & dark):
  - Every visible `.header__update-btn` (both server & app indicators shown) measures >= 44x44 CSS px
    with zero header overflow, zero control overlap, and zero document horizontal overflow.
  - Every visible `.menu button` in Feed (`.feed__more`) and Goals (`.goal__del`) action menus
    measures >= 44px height, unclipped, with zero horizontal overflow.
- Desktop 1280x800 (light & dark):
  - `.header__update-btn` stays compact (36x36 CSS px) and `.menu button` stays compact (< 42px high).
- Both themes (light & dark) at all viewports:
  - `.bubble--notice-important` resolves its `border-left-color` to `--primary` in light mode and
    `--accent-ink` in dark mode (distinct from `.bubble--notice`'s `--border` and never undefined
    `--accent`), with WCAG 2.2 relative-luminance contrast >= 3.0:1 against `--surface-2` and `--bg`.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None

ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "Chrome/126.0.0.0 Mobile Safari/537.36"
)


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:220]}")


def parse_rgb(css_color: str) -> tuple[int, int, int] | None:
    m = re.match(r"rgba?\(\s*(\d+),\s*(\d+),\s*(\d+)", css_color or "")
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def contrast_ratio(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> float:
    def lum(rgb: tuple[int, int, int]) -> float:
        vals = []
        for v in rgb:
            s = v / 255.0
            vals.append(s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4)
        return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]
    l1, l2 = lum(c1), lum(c2)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def seed(store, uid, anchor):
    store.events_append(anchor, "notice", {
        "title": "Routine background update",
        "text": "Normal notice border uses default --border.",
        "important": False,
    })
    store.events_append(anchor, "notice", {
        "title": "Important background update",
        "text": "Important notice border must resolve to a defined accent token.",
        "important": True,
    })
    store.feed_add(uid, "post", "Menu touch test post", "Body text for Feed action menu check.",
                   sources=[{"url": "https://example.test/menu"}])
    store.goal_add(uid, "Menu touch test goal", "Goal details for action menu check.")
    store.claim_greeting(uid)


MENU_INFO_JS = """() => Array.from(document.querySelectorAll('.menu button')).map(b => {
  const r = b.getBoundingClientRect();
  const clipped = b.scrollWidth > b.clientWidth + 1 || b.scrollHeight > b.clientHeight + 1;
  return {
    text: (b.innerText || '').trim(),
    w: +r.width.toFixed(2),
    h: +r.height.toFixed(2),
    clipped,
  };
})"""


def run_combo(browser, env, width: int, height: int, dark: bool) -> None:
    theme = "dark" if dark else "light"
    label = f"{width}x{height} {theme}"
    mobile = width < 768

    ctx_kwargs = {
        "viewport": {"width": width, "height": height},
        "has_touch": mobile,
        "bypass_csp": True,
        "service_workers": "block",
        "color_scheme": theme,
    }
    if mobile:
        ctx_kwargs["user_agent"] = ANDROID_UA
    ctx = browser.new_context(**ctx_kwargs)
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    # Serve both server & app updates available so both navbar update buttons appear naturally
    page.route("**/api/updates/indicators", lambda route: route.fulfill(
        status=200,
        content_type="application/json",
        body=json.dumps({
            "server_update_available": True,
            "server_update_supported": True,
            "available_version": "1.2.0",
        }),
    ))
    page.route("**/api/android", lambda route: route.fulfill(
        status=200,
        content_type="application/json",
        body=json.dumps({
            "available": True,
            "version": "1.2.0",
            "app_build": "build-apk-200",
            "min_sdk": 26,
            "abis": ["arm64-v8a"],
            "size": 12582912,
        }),
    ))

    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".bubble--notice-important", timeout=30000)
    expected_btns = 2 if mobile else 1
    page.wait_for_function(
        f"() => document.querySelectorAll('.header__update-btn:not([hidden])').length >= {expected_btns}",
        timeout=15000,
    )

    def shot(tag: str) -> None:
        if SHOTS is not None:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / f"{tag}-{width}-{theme}.png"))

    # --- 1. Header update buttons sizing + zero header overflow/overlap ---
    hdr = page.evaluate("""() => {
      const ov = document.documentElement.scrollWidth - document.documentElement.clientWidth;
      const header = document.querySelector('.header');
      const hdrOv = header ? header.scrollWidth - header.clientWidth : 0;
      const btns = [...document.querySelectorAll('.header__update-btn:not([hidden])')].map(b => {
        const r = b.getBoundingClientRect();
        return {
          kind: b.dataset.updateKind,
          w: +r.width.toFixed(2),
          h: +r.height.toFixed(2),
          left: +r.left.toFixed(1),
          right: +r.right.toFixed(1),
          top: +r.top.toFixed(1),
          bottom: +r.bottom.toFixed(1),
          clipped: b.scrollWidth > b.clientWidth + 1 || b.scrollHeight > b.clientHeight + 1,
        };
      });
      const peers = [
        ...document.querySelectorAll('.hamburger, .header__update-btn:not([hidden]), .avatar, .header__toggle'),
      ].map(el => el.getBoundingClientRect()).filter(r => r.width > 0 && r.height > 0);
      let overlap = false;
      for (let i = 0; i < peers.length; i++) {
        for (let j = i + 1; j < peers.length; j++) {
          const a = peers[i], b = peers[j];
          if (a.right > b.left + 1 && a.left < b.right - 1
              && a.bottom > b.top + 1 && a.top < b.bottom - 1) {
            overlap = true;
          }
        }
      }
      return {ov, hdrOv, overlap, btns};
    }""")
    if mobile:
        btns_ok = (len(hdr["btns"]) == 2
                   and all(b["w"] >= 44 and b["h"] >= 44 and not b["clipped"] for b in hdr["btns"]))
        check(f"[{label}] .header__update-btn >= 44x44 unclipped", btns_ok, hdr["btns"])
    else:
        btns_ok = (len(hdr["btns"]) >= 1
                   and all(abs(b["w"] - 36) < 1 and abs(b["h"] - 36) < 1 for b in hdr["btns"]))
        check(f"[{label}] desktop .header__update-btn stays 36x36", btns_ok, hdr["btns"])
    check(f"[{label}] header zero overflow and zero control overlap",
          hdr["ov"] <= 0 and hdr["hdrOv"] <= 0 and not hdr["overlap"],
          f"ov={hdr['ov']} hdrOv={hdr['hdrOv']} overlap={hdr['overlap']}")

    # --- 2. .bubble--notice-important border-left-color token & contrast ---
    notice = page.evaluate("""() => {
      const probe = (token) => {
        const d = document.createElement('div');
        d.style.color = `var(${token})`;
        document.body.appendChild(d);
        const val = getComputedStyle(d).color;
        d.remove();
        return val;
      };
      const norm = document.querySelector('.bubble--notice:not(.bubble--notice-important)');
      const imp = document.querySelector('.bubble--notice-important');
      return {
        normBorder: norm ? getComputedStyle(norm).borderLeftColor : '',
        impBorder: imp ? getComputedStyle(imp).borderLeftColor : '',
        impBg: imp ? getComputedStyle(imp).backgroundColor : '',
        pageBg: getComputedStyle(document.body).backgroundColor,
        primary: probe('--primary'),
        accentInk: probe('--accent-ink'),
        border: probe('--border'),
      };
    }""")
    expected_token_color = notice["accentInk"] if dark else notice["primary"]
    imp_rgb = parse_rgb(notice["impBorder"])
    surf_rgb = parse_rgb(notice["impBg"])
    bg_rgb = parse_rgb(notice["pageBg"])
    cr_surf = contrast_ratio(imp_rgb, surf_rgb) if (imp_rgb and surf_rgb) else 0.0
    cr_bg = contrast_ratio(imp_rgb, bg_rgb) if (imp_rgb and bg_rgb) else 0.0
    check(f"[{label}] .bubble--notice-important border uses defined accent token & >=3:1 contrast",
          notice["impBorder"] == expected_token_color
          and notice["impBorder"] != notice["normBorder"]
          and cr_surf >= 3.0 and cr_bg >= 3.0,
          f"imp={notice['impBorder']} expected={expected_token_color} norm={notice['normBorder']} "
          f"cr_surf={cr_surf:.2f} cr_bg={cr_bg:.2f}")
    shot("chat-notice")

    # --- 3. Feed .menu button targets ---
    page.evaluate("nav('feed')")
    page.wait_for_selector(".feed__more", timeout=15000)
    page.locator(".feed__more").first.click()
    page.wait_for_selector(".menu button", timeout=8000)
    feed_btns = page.evaluate(MENU_INFO_JS)
    feed_ov = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    if mobile:
        check(f"[{label}] Feed .menu button >= 44px high, unclipped, zero overflow",
              bool(feed_btns) and all(b["h"] >= 44 and not b["clipped"] for b in feed_btns) and feed_ov <= 0,
              f"ov={feed_ov} btns={feed_btns}")
    else:
        check(f"[{label}] desktop Feed .menu button stays compact (<42px)",
              bool(feed_btns) and all(b["h"] < 42 and not b["clipped"] for b in feed_btns),
              feed_btns)
    shot("feed-menu")

    # --- 4. Goals .menu button targets ---
    page.evaluate("nav('goals')")
    page.wait_for_selector(".goal__del", timeout=15000)
    page.locator(".goal__del").first.click()
    page.wait_for_selector(".menu button", timeout=8000)
    goal_btns = page.evaluate(MENU_INFO_JS)
    goal_ov = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    if mobile:
        check(f"[{label}] Goals .menu button >= 44px high, unclipped, zero overflow",
              bool(goal_btns) and all(b["h"] >= 44 and not b["clipped"] for b in goal_btns) and goal_ov <= 0,
              f"ov={goal_ov} btns={goal_btns}")
    else:
        check(f"[{label}] desktop Goals .menu button stays compact (<42px)",
              bool(goal_btns) and all(b["h"] < 42 and not b["clipped"] for b in goal_btns),
              goal_btns)
    shot("goals-menu")

    check(f"[{label}] zero page errors", not errors, errors)
    ctx.close()


def main() -> int:
    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, height in ((375, 812), (320, 568), (1280, 800)):
                for dark in (False, True):
                    run_combo(browser, env, width, height, dark)
            browser.close()
    finally:
        env.stop()

    failed = [name for name, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    if SHOTS is not None:
        print("shots in", SHOTS)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
