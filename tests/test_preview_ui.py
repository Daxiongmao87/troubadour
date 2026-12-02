"""The owner sees what the agent shows, in the chat, the Library and a worker's transcript.

Expected values, written before running (issue #5):

1. an attachment that arrives as its own early event AND again on the turn's
   final message is drawn ONCE
2. the caption of an early attachment is shown with it
3. a desktop frame (kind "frame") is working material: it sits inside the
   activity group, not as a top-level bubble
4. the Library shows an image artifact as a thumbnail (served inline), and
   opening it uses the same lightbox as the chat
5. an agent's "[notify: ...]" line is not shown in its bubble
6. a RUNNING project's transcript dialog refreshes by itself: an image the
   worker produces after the dialog opened appears without closing and
   reopening it
7. at 375 px nothing scrolls sideways and the image stays inside the column

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. Real Chromium
against a private server; a scripted model is not needed (events are seeded).
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import time
from pathlib import Path

UP = tempfile.mkdtemp(prefix="tbprevui-")
os.environ["TROUBADOUR_UPLOAD_ROOT"] = UP

from journey_kit import Env  # noqa: E402
from PIL import Image  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
IDS: dict = {}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def png(color) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (240, 160), color).save(buf, "PNG")
    return buf.getvalue()


def save_att(store, uid, chat, name, color):
    from server import uploads
    f = uploads.save_upload(uid, name, io.BytesIO(png(color)))
    return store.attachment_add(uid, chat, f["name"], f["mime"], f["size"], f["path"],
                                direction="assistant")


def seed(store, uid, chat):
    shown = save_att(store, uid, chat, "render.png", (200, 40, 40))
    frame = save_att(store, uid, chat, "frame.png", (40, 120, 200))
    IDS.update(shown=shown["id"], frame=frame["id"])
    store.events_append(chat, "user_message", {"text": "show me the render"})
    store.events_append(chat, "tool_call", {"call_id": "a", "name": "shell", "args": {"cmd": "render"}})
    store.events_append(chat, "tool_result", {"call_id": "a", "ok": True, "output": "done"})
    # a screenshot turn: the tool rows, then the frame, run together (a run of
    # one is never wrapped); then the file the agent chose to show
    store.events_append(chat, "attachment", {"attachments": [frame], "kind": "frame"})
    store.events_append(chat, "attachment", {"attachments": [shown], "caption": "rendered frame 1"})
    store.events_append(chat, "assistant_message", {
        "text": "Here it is.\n[notify: none]", "attachments": [shown]})
    rel = "workspace/artifacts/pic.png"
    p = Path(os.environ["TROUBADOUR_SANDBOX_ROOT"]) / str(uid) / "config" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(png((30, 160, 90)))
    store.artifacts_add(uid, chat, "pic.png", "png", rel)
    proj = store.project_add(uid, "live job", "keep working", time.time() + 3600, 5, 100000)
    store.project_set(proj["id"], {"status": "running", "next_check_at": time.time() + 3600})
    store.events_append(proj["chat_id"], "assistant_message", {"text": "starting the render"})
    IDS.update(worker=proj["chat_id"], project=proj["id"])


env = Env(seed=seed, steps=[{"role": "assistant", "content": "ok"}]).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, label in ((1280, "desktop"), (375, "phone")):
            ctx = browser.new_context(viewport={"width": width, "height": 900}, bypass_csp=True,
                                      service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
            page = ctx.new_page()
            page.goto(env.base, wait_until="domcontentloaded")
            page.wait_for_selector(".chat__inner > .bubble--agent", timeout=30000)
            page.wait_for_timeout(1500)
            n = page.locator(f"img[src*='/api/attachments/{IDS['shown']}/raw']").count()
            check(f"1. [{label}] an attachment sent early and again on the final message is drawn once",
                  n == 1, f"drawn {n} times")
            if width == 1280:
                check("2. the caption shows with the early attachment",
                      page.locator(".bubble--attach:has-text('rendered frame 1')").count() == 1)
                top_level = page.locator(f".chat__inner > .bubble--attach img[src*='/api/attachments/{IDS['frame']}/raw']").count()
                in_group = page.locator(f"details.actgroup img[src*='/api/attachments/{IDS['frame']}/raw']").count()
                check("3. a desktop frame sits inside the activity group, not as its own bubble",
                      in_group == 1 and top_level == 0, f"group={in_group} top-level={top_level}")
                txt = page.locator(".chat__inner").text_content()
                check("5. the notify line is not shown", "[notify" not in txt and "Here it is." in txt, txt[-120:])
            sw = page.evaluate("document.documentElement.scrollWidth")
            box = page.locator(f"img[src*='/api/attachments/{IDS['shown']}/raw']").first.bounding_box()
            check(f"7. [{label}] nothing scrolls sideways and the image stays in the column",
                  sw <= width and box and box["x"] + box["width"] <= width + 1, f"sw={sw} box={box}")
            page.screenshot(path=str(Path(env.tmp) / f"preview_chat_{width}.png"))

            page.click(".tab[data-tab='library']")
            page.wait_for_selector(".lib-card", timeout=15000)
            thumbs = page.locator("img.lib-card__thumb")
            src = thumbs.first.get_attribute("src") if thumbs.count() else ""
            check(f"4a. [{label}] the Library shows an image artifact as a thumbnail, inline",
                  thumbs.count() == 1 and "inline=1" in (src or ""), str(src))
            page.screenshot(path=str(Path(env.tmp) / f"preview_library_{width}.png"))
            page.click(".lib-card")
            ok = page.locator(".lightbox img").count() == 1
            check(f"4b. [{label}] opening it uses the chat's lightbox", ok)
            page.keyboard.press("Escape")

            if width == 1280:
                page.click(".tab[data-tab='projects']")
                page.wait_for_selector(".list-item[data-id]", timeout=15000)
                page.locator(".list-item[data-id] button:has-text('Transcript')").first.click()
                page.wait_for_selector(".lib-preview:has-text('starting the render')", timeout=15000)
                # the worker produces an image after the dialog opened
                late = save_att(env.store, env.uid, IDS["worker"], "late.png", (250, 190, 20))
                env.store.events_append(IDS["worker"], "attachment", {"attachments": [late], "caption": "a late frame"})
                try:
                    page.wait_for_selector(f".lib-preview img[src*='/api/attachments/{late['id']}/raw']",
                                           timeout=20000)
                    shown = True
                except Exception:  # noqa: BLE001
                    shown = False
                check("6. a running project's transcript refreshes by itself", shown)
                page.screenshot(path=str(Path(env.tmp) / "preview_transcript_1280.png"))
            ctx.close()
        print("shots in", env.tmp)
        browser.close()
finally:
    env.stop()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
