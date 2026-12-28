"""Regression test for #237: keyboard focus retention in Settings -> Access, Invites, Avatar & Saved cards.

Expected values, written before implementing the fix:
1. At 375x812 and 1280x800 (light & dark), changing `#set-reg-mode` saves the
   policy and keeps `document.activeElement` off `BODY` on visible, unobscured
   `#set-reg-mode`.
2. A delayed `#set-reg-mode` PUT does not steal focus moved outside Access
   (e.g., to `#cron-add`).
3. Revoking the first of two active invites via keyboard moves focus to the
   adjacent remaining active invite's `Revoke` button (visible, unobscured).
4. A failed invite Revoke (simulated 500) alerts with `.toast--error` and
   returns focus to that invite's `Revoke` button.
5. Revoking the last active invite via keyboard moves focus to `#invite-label`
   (visible, unobscured).
6. Resetting a custom agent avatar via keyboard hides `Reset avatar` and moves
   focus to the visible, unobscured `Upload avatar` button.
7. Deleting the first of two saved card templates via keyboard moves focus to
   the remaining template's `Delete` button (visible, unobscured).
8. Deleting the last saved card template via keyboard moves focus off `BODY`
   to the focusable empty-state hint inside `.settings-cards`.
9. Zero page errors and zero horizontal overflow at all 4 combos.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from _png import PNG_1X1
from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None

STATE_JS = r"""() => {
  const a = document.activeElement;
  const r = a ? a.getBoundingClientRect() : null;
  const clip = document.querySelector('.content')?.getBoundingClientRect();
  const visible = !!(r && r.width > 0 && r.height > 0 && clip
    && r.top >= clip.top - 1 && r.bottom <= clip.bottom + 1
    && r.left >= 0 && r.right <= innerWidth + 1);
  const cx = r ? Math.min(innerWidth - 1, Math.max(0, r.left + r.width / 2)) : 0;
  const cy = r ? Math.min(innerHeight - 1, Math.max(0, r.top + r.height / 2)) : 0;
  const hit = r ? document.elementFromPoint(cx, cy) : null;
  const unobscured = !!(hit && (a === hit || a.contains(hit)));
  const row = a && a.closest ? a.closest('.invite-row') : null;
  const rowHead = row ? (row.querySelector('.invite-row__head')?.textContent || '').trim() : '';
  const toasts = [...document.querySelectorAll('#toasts .toast')].map((t) => ({
    text: (t.textContent || '').trim(),
    role: t.getAttribute('role'),
    isError: t.classList.contains('toast--error'),
  }));
  return {
    body: a === document.body,
    tag: a ? a.tagName : null,
    id: a ? a.id : '',
    text: a ? (a.textContent || '').trim().slice(0, 60) : '',
    inAccess: !!(document.querySelector('.settings-access')?.contains(a)),
    inIdentity: !!(document.querySelector('.settings-identity')?.contains(a)),
    inCards: !!(document.querySelector('.settings-cards')?.contains(a)),
    rowHead,
    visible,
    unobscured,
    errorToasts: toasts.filter((t) => t.isError && t.role === 'alert').length,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def check(name: str, ok: bool, detail="") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def shot(page, name: str, width: int, dark: bool) -> None:
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def clear_toasts(page) -> None:
    page.evaluate("() => { const b = document.querySelector('#toasts'); if (b) b.textContent = ''; }")


def seed_avatar(store, uid, anchor):
    up_root = Path(os.environ.get("TROUBADOUR_UPLOAD_ROOT")
                   or (Path(store._db_path).parent / "uploads"))
    (up_root / str(uid)).mkdir(parents=True, exist_ok=True)
    rel = f"{uid}/avatar.png"
    (up_root / rel).write_bytes(PNG_1X1)
    att = store.attachment_add(uid, anchor, "avatar.png", "image/png", len(PNG_1X1), rel)
    store.set_agent_avatar(uid, att["id"])
    store.claim_greeting(uid)


def run_combo(browser, width: int, height: int, dark: bool) -> None:
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    mobile = width <= 767
    env = Env(seed=seed_avatar, steps=[{"role": "assistant", "content": "ok"}])
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=mobile,
        bypass_csp=True,
        service_workers="block",
        color_scheme="dark" if dark else "light",
    )
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    try:
        env.start()
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(env.base, wait_until="domcontentloaded")
        page.wait_for_selector(".composer__ta", timeout=30000)

        # Seed 2 active invites and 2 saved card templates through the real APIs
        page.evaluate("""async () => {
          await fetch('/api/access/config', {
            method: 'PUT', headers: {'content-type': 'application/json'},
            body: JSON.stringify({registration_mode: 'open'}),
          });
          for (const lbl of ['Invite Alpha', 'Invite Beta']) {
            await fetch('/api/invites', {
              method: 'POST', headers: {'content-type': 'application/json'},
              body: JSON.stringify({label: lbl, max_uses: 1, expires_in_days: 7}),
            });
          }
          for (const [name, title] of [['alpha-card', 'Alpha Card'], ['beta-card', 'Beta Card']]) {
            await fetch('/api/card-templates/' + name, {
              method: 'PUT', headers: {'content-type': 'application/json'},
              body: JSON.stringify({
                description: title + ' description',
                spec: {title, components: [{type: 'markdown', content: 'hello'}]},
              }),
            });
          }
        }""")

        page.evaluate("nav('settings')")
        page.wait_for_selector("#set-reg-mode", timeout=15000)
        page.wait_for_function(
            "() => document.querySelectorAll('.settings-access .invite-row button').length === 2",
            timeout=15000,
        )
        page.wait_for_function(
            "() => document.querySelectorAll('.settings-cards .invite-row').length === 2",
            timeout=15000,
        )

        # --- 1. Change #set-reg-mode -> keeps focus on #set-reg-mode ---
        sel = page.locator("#set-reg-mode")
        sel.scroll_into_view_if_needed()
        sel.focus()
        sel.select_option("invite-owner")
        page.wait_for_function(
            "() => document.querySelector('#set-reg-mode')?.value === 'invite-owner' && !document.querySelector('#set-reg-mode').disabled",
            timeout=8000,
        )
        page.wait_for_timeout(250)
        st = page.evaluate(STATE_JS)
        check(f"1. [{label}] changing #set-reg-mode keeps focus on visible #set-reg-mode",
              not st["body"] and st["id"] == "set-reg-mode" and st["inAccess"]
              and st["visible"] and st["unobscured"],
              st)
        shot(page, "reg-mode", width, dark)
        clear_toasts(page)

        # --- 2. Delayed #set-reg-mode PUT does not steal focus moved to #cron-add ---
        page.evaluate("""() => {
          const orig = window.fetch;
          window._origFetch237 = orig;
          window.fetch = async (...args) => {
            const url = String(args[0] || '');
            const method = (args[1]?.method || 'GET').toUpperCase();
            if (url.includes('/api/access/config') && method === 'PUT' && !window._regHeldDone) {
              window._regHeld = true;
              await new Promise((r) => { window._releaseReg = r; });
              window._regHeldDone = true;
            }
            return orig(...args);
          };
        }""")
        sel = page.locator("#set-reg-mode")
        sel.scroll_into_view_if_needed()
        sel.focus()
        sel.select_option("invite-user")
        page.wait_for_function("() => window._regHeld === true", timeout=8000)
        cron_add = page.locator("#cron-add")
        cron_add.scroll_into_view_if_needed()
        cron_add.focus()
        page.evaluate("() => window._releaseReg()")
        page.wait_for_function(
            "() => document.querySelector('#set-reg-mode')?.value === 'invite-user' && !document.querySelector('#set-reg-mode').disabled",
            timeout=8000,
        )
        page.wait_for_timeout(250)
        st = page.evaluate(STATE_JS)
        page.evaluate("() => { window.fetch = window._origFetch237; }")
        check(f"2. [{label}] delayed #set-reg-mode PUT does not steal focus moved to #cron-add",
              st["id"] == "cron-add" and not st["body"],
              {"id": st["id"], "body": st["body"], "tag": st["tag"]})
        clear_toasts(page)

        # --- 3. Revoke 1st of 2 active invites -> focuses 2nd active invite's Revoke ---
        rev_btns = page.locator(".settings-access .invite-row button")
        second_head = page.locator(".settings-access .invite-row").nth(1).locator(".invite-row__head").inner_text().strip()
        rev_btns.nth(0).scroll_into_view_if_needed()
        rev_btns.nth(0).focus()
        page.keyboard.press("Enter")
        page.wait_for_function(
            "() => document.querySelectorAll('.settings-access .invite-row button').length === 1",
            timeout=8000,
        )
        page.wait_for_timeout(250)
        st = page.evaluate(STATE_JS)
        check(f"3. [{label}] revoking 1st invite focuses remaining active invite Revoke",
              not st["body"] and st["inAccess"] and st["text"] == "Revoke"
              and second_head.split()[0] in st["rowHead"]
              and st["visible"] and st["unobscured"],
              {"rowHead": st["rowHead"], "want": second_head, "text": st["text"],
               "body": st["body"], "visible": st["visible"], "unobscured": st["unobscured"]})
        shot(page, "invite-revoke-next", width, dark)
        clear_toasts(page)

        # --- 4. Failed invite Revoke alerts and returns focus to Revoke button ---
        fail_once = {"hit": False}

        def fail_revoke(route):
            if route.request.method == "DELETE" and not fail_once["hit"]:
                fail_once["hit"] = True
                route.fulfill(status=500, content_type="application/json",
                              body='{"detail":"simulated revoke failure"}')
            else:
                route.continue_()

        page.route("**/api/invites/*", fail_revoke)
        only_rev = page.locator(".settings-access .invite-row button").first
        only_rev.scroll_into_view_if_needed()
        only_rev.focus()
        page.keyboard.press("Enter")
        page.wait_for_selector("#toasts .toast", timeout=8000)
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        page.unroute("**/api/invites/*", fail_revoke)
        check(f"4. [{label}] failed invite Revoke alerts and returns focus to Revoke",
              fail_once["hit"] and st["errorToasts"] >= 1
              and not st["body"] and st["inAccess"] and st["text"] == "Revoke"
              and st["visible"] and st["unobscured"],
              st)
        clear_toasts(page)

        # --- 5. Revoke last active invite -> moves focus to #invite-label ---
        only_rev = page.locator(".settings-access .invite-row button").first
        only_rev.scroll_into_view_if_needed()
        only_rev.focus()
        page.keyboard.press("Enter")
        page.wait_for_function(
            "() => document.querySelectorAll('.settings-access .invite-row button').length === 0",
            timeout=8000,
        )
        page.wait_for_timeout(250)
        st = page.evaluate(STATE_JS)
        check(f"5. [{label}] revoking last active invite moves focus to #invite-label",
              not st["body"] and st["id"] == "invite-label" and st["inAccess"]
              and st["visible"] and st["unobscured"],
              st)
        shot(page, "invite-revoke-empty", width, dark)
        clear_toasts(page)

        # --- 6. Reset seeded custom agent avatar via keyboard -> moves focus to Upload avatar ---
        reset_btn = page.locator(".settings-identity button", has_text="Reset avatar")
        reset_btn.wait_for(state="visible", timeout=10000)
        reset_btn.scroll_into_view_if_needed()
        reset_btn.focus()
        page.keyboard.press("Enter")
        reset_btn.wait_for(state="hidden", timeout=8000)
        page.wait_for_timeout(200)
        st = page.evaluate(STATE_JS)
        check(f"6. [{label}] resetting avatar via keyboard focuses visible Upload avatar",
              not st["body"] and st["inIdentity"] and st["text"] == "Upload avatar"
              and st["visible"] and st["unobscured"],
              st)
        shot(page, "avatar-reset", width, dark)
        clear_toasts(page)

        # --- 7. Delete 1st of 2 saved card templates -> focuses remaining template Delete ---
        card_del = page.locator(".settings-cards .invite-row .btn--danger-ghost")
        second_tpl = page.locator(".settings-cards .invite-row").nth(1).locator(".invite-row__head").inner_text().strip()
        card_del.nth(0).scroll_into_view_if_needed()
        card_del.nth(0).focus()
        page.keyboard.press("Enter")
        page.wait_for_function(
            "() => document.querySelectorAll('.settings-cards .invite-row').length === 1",
            timeout=8000,
        )
        page.wait_for_timeout(250)
        st = page.evaluate(STATE_JS)
        check(f"7. [{label}] deleting 1st saved card template focuses remaining Delete",
              not st["body"] and st["inCards"] and st["text"] == "Delete"
              and st["rowHead"] == second_tpl and st["visible"] and st["unobscured"],
              {"rowHead": st["rowHead"], "want": second_tpl, "text": st["text"],
               "body": st["body"], "visible": st["visible"], "unobscured": st["unobscured"]})
        shot(page, "card-delete-next", width, dark)
        clear_toasts(page)

        # --- 8. Delete last saved card template -> focuses empty-state hint inside .settings-cards ---
        last_del = page.locator(".settings-cards .invite-row .btn--danger-ghost").first
        last_del.scroll_into_view_if_needed()
        last_del.focus()
        page.keyboard.press("Enter")
        page.wait_for_function(
            "() => document.querySelectorAll('.settings-cards .invite-row').length === 0",
            timeout=8000,
        )
        page.wait_for_timeout(250)
        st = page.evaluate(STATE_JS)
        check(f"8. [{label}] deleting last saved card template focuses empty-state fallback",
              not st["body"] and st["inCards"] and "No saved card templates" in st["text"]
              and st["visible"] and st["unobscured"],
              st)
        shot(page, "card-delete-empty", width, dark)

        check(f"9a. [{label}] zero page errors", not errors, errors[:3])
        check(f"9b. [{label}] zero horizontal overflow", st["overflow"] <= 0, st["overflow"])
    finally:
        ctx.close()
        env.stop()


def main() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height, dark in ((375, 812, False), (375, 812, True),
                                    (1280, 800, False), (1280, 800, True)):
            try:
                run_combo(browser, width, height, dark)
            except Exception as exc:
                check(f"run [{width}x{height} {'dark' if dark else 'light'}] completed",
                      False, str(exc).splitlines()[0])
        browser.close()

    failed = [name for name, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    if SHOTS is not None:
        print("shots in", SHOTS)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
