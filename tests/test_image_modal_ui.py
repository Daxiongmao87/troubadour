"""Image dialogs isolate the background and its global chat-delete Undo key.

Click real stored image thumbnails in Chat and Library on desktop and mobile.
A keyboard focus attempt must stay in the modal, which Escape dismisses. A
pending sidebar deletion must not be undone with Ctrl+Z from inside a modal.
The same shortcut must work after the modal closes.
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

with tempfile.TemporaryDirectory(prefix="tb-image-modal-") as upload_root:
    os.environ["TROUBADOUR_UPLOAD_ROOT"] = upload_root
    from journey_kit import Env
    from server import uploads

    RESULTS: list[tuple[str, bool]] = []

    def check(name, ok, detail=""):
        RESULTS.append((name, bool(ok)))
        print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)

    def seed(store, uid, chat):
        buf = io.BytesIO()
        Image.new("RGB", (240, 160), (170, 50, 40)).save(buf, "PNG")
        data = buf.getvalue()
        f = uploads.save_upload(uid, "render.png", io.BytesIO(data))
        row = store.attachment_add(uid, chat, f["name"], f["mime"], f["size"],
                                   f["path"], direction="assistant")
        store.events_append(chat, "assistant_message", {
            "text": "Here is the render.", "attachments": [row]})
        rel = "workspace/artifacts/render.png"
        path = Path(os.environ["TROUBADOUR_SANDBOX_ROOT"]) / str(uid) / "config" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        store.artifacts_add(uid, chat, "render.png", "png", rel)
        store.chat_create(uid, "Side task", "side")
        store.claim_greeting(uid)

    def run(browser, env, width, height, dark):
        label = f"{width}px {'dark' if dark else 'light'}"
        ctx = browser.new_context(viewport={"width": width, "height": height},
                                  has_touch=width <= 375, service_workers="block",
                                  color_scheme="dark" if dark else "light")
        if dark:
            ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(env.base, wait_until="domcontentloaded")
        thumb = page.locator(".chat__inner img[alt='render.png']")
        thumb.wait_for(timeout=30000)
        for surface in ("chat", "library"):
            if surface == "library":
                page.locator(".tab[data-tab='library']").click()
                page.locator(".lib-card__thumb").wait_for()
                page.locator(".lib-card").first.click()
            else:
                thumb.click()
            dialog = page.locator(".lightbox[role='dialog'][aria-modal='true']")
            dialog.wait_for()
            state = page.evaluate("""() => {
                const app = document.querySelector('#app');
                const modal = document.querySelector('.lightbox');
                const initial = modal.contains(document.activeElement);
                const bg = document.querySelector('.header__toggle') || document.querySelector('.tab');
                bg.focus();
                return {inert: app.inert, initial, bgFocused: document.activeElement === bg,
                        inModal: modal.contains(document.activeElement)};
            }""")
            check(f"{label} {surface}: image dialog inerts app and contains focus",
                  state["inert"] and state["initial"] and not state["bgFocused"]
                  and state["inModal"], state)
            # Ensure Escape is exercised on the modal even on a failing baseline.
            dialog.locator("a").focus()
            page.keyboard.press("Escape")
            dialog.wait_for(state="detached")
            check(f"{label} {surface}: Escape clears app inertness",
                  not page.locator("#app").evaluate("(app) => app.inert"))
        check(f"{label}: no browser errors", not errors, errors)
        ctx.close()

    def run_undo(browser, env):
        ctx = browser.new_context(viewport={"width": 1280, "height": 800},
                                  service_workers="block")
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
        page = ctx.new_page()
        page.goto(env.base, wait_until="domcontentloaded")
        thumb = page.locator(".chat__inner img[alt='render.png']")
        thumb.wait_for(timeout=30000)
        side = page.locator(".thread__title", has_text="Side task")
        page.locator(".thread", has_text="Side task").locator("[aria-label='Delete chat']").focus()
        page.keyboard.press("Enter")
        undo = page.locator(".toast__action", has_text="Undo")
        undo.wait_for()
        side.wait_for(state="detached")
        thumb.click()
        dialog = page.locator(".lightbox")
        dialog.wait_for()
        page.keyboard.press("Control+z")
        # The action is synchronous; row refresh may be async. Inspect the toast
        # rather than relying on a fixed sleep for the sidebar list to reload.
        state = {"modal": dialog.count(), "undo": undo.count(), "side": side.count()}
        check("Ctrl+Z inside image dialog leaves pending Undo untouched",
              state["modal"] == 1 and state["undo"] == 1 and state["side"] == 0, state)
        dialog.locator("a").focus()
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached")
        was_pending = undo.count() == 1
        if was_pending:
            page.keyboard.press("Control+z")
        side.wait_for()
        check("closing the dialog enables pending keyboard Undo",
              was_pending and side.count() == 1)
        ctx.close()

    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, height in ((1280, 800), (375, 812)):
                for dark in (False, True):
                    run(browser, env, width, height, dark)
            run_undo(browser, env)
            browser.close()
    finally:
        env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(bool(failed))
