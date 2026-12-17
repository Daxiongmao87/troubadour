"""A project's approval offers only what can be honoured (audit E-5, UI).

The Approvals tab shows Deny and Allow
always - no Allow-once - for an approval that came from an unattended
project, with a line saying why; an ordinary approval keeps all three.
Clicking Allow always settles the row as "always allowed" and the server
holds the grant. Real Chromium at 1280x800 and 375x812.

Script-style: PASS/FAIL per check, TOTAL n FAIL m, non-zero on any FAIL.
"""
from __future__ import annotations

import sys
import time

from journey_kit import Ctx, Env, VIEWPORTS


def seed(store, uid, anchor):
    """One unattended project approval per viewport (distinct purposes).

    The ordinary approval is created AFTER boot (see main): Store boot
    expires every pending approval of a human chat, by design (E-3).
    """
    for vp in ("d", "m"):
        p = store.project_add(uid, f"Unattended job {vp}", "spec", time.time())
        store.project_set(p["id"], {"status": "waiting"})
        aid = store.approvals_create(uid, p["chat_id"], "shell", "write",
                                     {"cmd": "x"}, f"project purpose {vp}")
        store.feed_add(uid, "needs_you", "Approval needed: shell", "run x",
                       chat_id=p["chat_id"], important=True, ref_id=aid)


RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:140]}")


def main():
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright
    env = Env(seed=seed).start()
    env.store.approvals_create(env.uid, env.chat, "fs.write", "write", {},
                               "ordinary write")
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            for vp in VIEWPORTS:
                ctx = Ctx(env, b, vp, "PAU")
                pg = ctx.page()
                pg.wait_for_selector(".sidebar", state="attached")
                pg.click(".tab[data-tab=approvals]")
                pg.wait_for_selector(".list-item")
                rows = pg.locator(".list-item")
                proj = rows.filter(has_text=f"project purpose {vp}")
                plain = rows.filter(has_text="ordinary write")
                pb = proj.locator(".btn").all_text_contents()
                check(f"{vp}: project approval offers Deny + Allow always only",
                      pb == ["Deny", "Allow always"], pb)
                check(f"{vp}: it says why", "unattended" in proj.text_content(),
                      proj.text_content()[:80])
                ob = plain.locator(".btn").all_text_contents()
                check(f"{vp}: an ordinary approval keeps all three",
                      ob == ["Deny", "Allow", "Allow always"], ob)
                ctx.shot(pg, "tab")
                proj.locator(".btn--primary").click()
                # The server saves the grant before the UI updates the chip.
                try:
                    proj.locator(".chip--always").wait_for(state="visible", timeout=10000)
                except PlaywrightTimeoutError:
                    pass  # Report the actual row state below and still check the grant.
                check(f"{vp}: Allow always settles the row",
                      proj.locator(".chip--always").count() == 1,
                      proj.locator(".chip").all_text_contents())
                if vp == "d":
                    check("the grant is stored",
                          env.store.grant_check(env.uid, "shell"))
                    with env.store._lock:
                        env.store._conn.execute("DELETE FROM grants")
                        env.store._conn.commit()
                ctx.close()
            b.close()
    finally:
        env.stop()
    n_fail = sum(1 for r in RESULTS if not r)
    print(f"TOTAL {len(RESULTS)} FAIL {n_fail}")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
