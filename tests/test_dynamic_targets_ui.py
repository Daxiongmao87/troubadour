"""Dynamic chat/card/attachment/preview controls meet pointer-target floors.

Expected values, written before running:
- Mobile 375x812 light/dark and 320x568 light: at least 44x44 CSS px for
  .codeblock__copy, .file-card__dl, bubble a.b__attach__dlbtn, lightbox
  a.b__attach__dlbtn, .queued-row__btn (Send now and ✕), .card__choice-opt,
  .card__checkbox, .fprev__close and every visible .copybtn.
- Desktop 1280x800 light/dark: every visible .copybtn >=24x24 (message
  meta, tool head, group bar); other dynamic controls keep their compact
  sizes (file-card download 26, bubble attachment download 26, lightbox
  download 34, queued row 26, preview close 30, card choices 38,
  codeblock copy 24).
- Interactions stay intact: code Copy doesn't toggle a disclosure, file
  and image download anchors carry download/href, lightbox opens/Escape
  closes, preview closes from its corner button, card choice/checkbox
  select, and cancelling a real queued row via ✕ removes it.
- No horizontal overflow, clipped target boxes or page errors; screenshots
  at 375 and 1280 light/dark inspected.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import base64
import os
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image
from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None
FLOOR = 44
DESKTOP_FLOOR = 24
UPLOADS = tempfile.mkdtemp(prefix="tbup-", dir=os.environ.get("TMPDIR"))
os.environ["TROUBADOUR_UPLOAD_ROOT"] = UPLOADS

MD = """Here is the helper:

```python
def hello(name):
    print("hi", name)
    return name
```

Generated file: `workspace/notes.md`
"""

SPEC = {
    "version": 1, "title": "Deployment Preferences", "size": "normal",
    "components": [
        {"type": "text", "text": "Choose your deployment settings below.", "style": "body"},
        {"type": "form", "id": "deploy_form", "submit_label": "Apply deployment",
         "message": "Submit deployment preferences", "children": [
             {"type": "input", "name": "env_name", "label": "Environment name",
              "placeholder": "production", "required": True},
             {"type": "choice", "name": "tier", "label": "Tier", "required": True,
              "options": [{"label": "Standard", "value": "std"},
                          {"label": "High Availability", "value": "ha"}]},
             {"type": "checkbox", "name": "confirm", "label": "Confirm rollout", "required": True},
             {"type": "button", "label": "Apply deployment", "style": "primary",
              "action": {"type": "send", "form": "deploy_form",
                         "message": "Deployment confirmed"}},
         ]},
    ],
}


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:230]}")


def seed(store, uid, anchor):
    ws = Path(os.environ["TROUBADOUR_SANDBOX_ROOT"]) / str(uid) / "config" / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "notes.md").write_text("# Report\n\nNotes for the review.")
    up = Path(os.environ["TROUBADOUR_UPLOAD_ROOT"]) / str(uid)
    up.mkdir(parents=True, exist_ok=True)
    img_path = up / "photo.png"
    Image.new("RGB", (240, 140), (37, 84, 232)).save(img_path)
    row = store.attachment_add(uid, anchor, "photo.png", "image/png",
                              img_path.stat().st_size, f"{uid}/photo.png")
    store.events_append(anchor, "user_message",
                        {"text": "photo", "attachments": [row]})
    store.events_append(anchor, "tool_call",
                        {"call_id": "c1", "name": "shell.run", "args": {"cmd": "ls"}})
    store.events_append(anchor, "tool_result",
                        {"call_id": "c1", "name": "shell.run", "ok": True,
                         "output": "output line\n" * 20})
    store.events_append(anchor, "assistant_message", {"text": MD})
    store.events_append(anchor, "card", {"spec": SPEC, "source": "Agent"})
    store.claim_greeting(uid)


BOX_JS = r"""(selector) => {
  const els = [...document.querySelectorAll(selector)].filter(el => {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    if (el.checkVisibility && !el.checkVisibility({checkVisibilityCSS: true, checkOpacity: false})) return false;
    return true;
  });
  return els.map(el => {
    const r = el.getBoundingClientRect();
    const label = (el.getAttribute('aria-label') || el.innerText || el.value || '')
      .trim().replace(/\s+/g, ' ').slice(0, 36);
    return {w: +r.width.toFixed(1), h: +r.height.toFixed(1), text: label,
      clipped: el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1};
  });
}"""


def boxes(page, selector):
    return page.evaluate(BOX_JS, selector)


def require(page, label, selector, floor, min_count=1):
    items = boxes(page, selector)
    present = len(items) >= min_count
    bad = [x for x in items if x["w"] < floor or x["h"] < floor or x["clipped"]]
    check(f"[{label}] {selector} >= {floor}x{floor} (n={len(items)})",
          present and not bad, bad[:4] or items[:4])
    return items


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def check_desktop_compacts(page, label):
    for selector, expected, tol in [
        (".codeblock__copy", 24, 2),
        (".file-card__dl", 26, 2),
        (".bubble--user a.b__attach__dlbtn", 26, 2),
        (".card__choice-opt", 38, 2),
    ]:
        items = boxes(page, selector)
        ok = bool(items) and all(abs(x["h"] - expected) <= tol for x in items)
        check(f"[{label}] desktop {selector} stays about {expected}px high",
              ok, items[:3])


def http_ok(page, href):
    if not href:
        return False
    return page.evaluate("""async (h) => {
      try { const r = await fetch(h, {credentials: 'same-origin'}); return r.ok; }
      catch (e) { return false; }
    }""", href)


def run_combo(browser, env, width, height, dark, screenshot=True):
    label = f"{width}px {'dark' if dark else 'light'}"
    mobile = width <= 767
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=mobile, bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_selector(".file-card", timeout=15000)
    page.wait_for_selector(".codeblock__copy", timeout=15000)
    page.wait_for_selector(".bubble--user .b__attach img", timeout=15000)
    page.wait_for_timeout(800)

    # Closed actgroup: code copy, file-card download, attachments, card, copy buttons.
    if mobile:
        require(page, label, ".codeblock__copy", FLOOR)
        require(page, label, ".file-card__dl", FLOOR)
        require(page, label, ".bubble--user a.b__attach__dlbtn", FLOOR)
        require(page, label, ".card__choice-opt", FLOOR, min_count=2)
        require(page, label, ".card__checkbox", FLOOR)
        require(page, label, ".copybtn", FLOOR)
    else:
        require(page, label, ".copybtn", DESKTOP_FLOOR)
        check_desktop_compacts(page, label)
    shot(page, "controls-chat", width, dark)

    # Code Copy must not toggle a parent disclosure (it is not inside one)
    # and the file download link resolves with a download URL.
    before_open = page.locator("details[open]").count()
    page.locator(".codeblock__copy").click()
    page.wait_for_timeout(250)
    check(f"[{label}] code Copy keeps disclosures unchanged",
          page.locator("details[open]").count() == before_open and not errors, errors)
    dl = page.locator(".file-card__dl").first
    check(f"[{label}] file-card download link carries download/href",
          dl.get_attribute("download") == "notes.md"
          and "/api/files/raw" in (dl.get_attribute("href") or "")
          and http_ok(page, dl.get_attribute("href")),
          {"download": dl.get_attribute("download"), "href": dl.get_attribute("href")})
    att_dl = page.locator(".bubble--user a.b__attach__dlbtn").first
    check(f"[{label}] attachment download link carries download/href",
          att_dl.get_attribute("download") == "photo.png"
          and http_ok(page, att_dl.get_attribute("href")),
          {"download": att_dl.get_attribute("download"), "href": att_dl.get_attribute("href")})

    # Image lightbox opens, its download control is >= floor, Escape closes.
    page.locator(".bubble--user .b__attach img").first.click()
    page.wait_for_selector(".lightbox", timeout=5000)
    page.wait_for_timeout(250)
    if mobile:
        require(page, label, ".lightbox a.b__attach__dlbtn", FLOOR)
    else:
        items = boxes(page, ".lightbox a.b__attach__dlbtn")
        check(f"[{label}] lightbox download stays 34px on desktop",
              bool(items) and all(abs(x["h"] - 34) <= 2 for x in items), items)
    shot(page, "controls-lightbox", width, dark)
    page.keyboard.press("Escape")
    page.wait_for_function("!document.querySelector('.lightbox')", timeout=5000)

    # File preview modal opens from the card, close target meets floor, close works.
    page.locator(".file-card").first.click()
    page.wait_for_selector(".modal__card.fprev", timeout=5000)
    page.wait_for_timeout(450)
    if mobile:
        require(page, label, ".fprev__close", FLOOR)
        require(page, label, ".modal__card.fprev .fprev__dl", FLOOR)
    else:
        items = boxes(page, ".fprev__close")
        check(f"[{label}] desktop .fprev__close stays about 30px high",
              bool(items) and all(abs(x["h"] - 30) <= 3 for x in items), items)
    shot(page, "controls-preview", width, dark)
    page.locator(".fprev__close").click()
    page.wait_for_selector(".modal__card.fprev", state="detached", timeout=5000)

    # Open the activity group so tool-head Copy controls are measured.
    group = page.locator(".actgroup > summary").first
    if group.count():
        group.click()
        page.wait_for_selector(".actgroup[open] .tool__head .copybtn", timeout=5000)
        page.wait_for_timeout(250)
        if mobile:
            require(page, label, ".actgroup[open] .copybtn", FLOOR)
        else:
            require(page, label, ".tool__head .copybtn", DESKTOP_FLOOR)
            require(page, label, ".actgroup__bar .copybtn", DESKTOP_FLOOR)
        page.locator(".actgroup > summary").first.click()
        page.wait_for_timeout(200)

    # Interactive card: select the radio choice and confirm checkbox.
    page.locator(".card__choice-opt").first.click()
    page.locator(".card__checkbox").first.click()
    selected = page.evaluate("""() => ({
      radio: [...document.querySelectorAll('.card__choice-opt input')].some(i => i.checked),
      check: [...document.querySelectorAll('.card__checkbox input')].some(i => i.checked),
      button: [...document.querySelectorAll('.card__btn')].every(b => !b.disabled),
    })""")
    check(f"[{label}] interactive card choice/checkbox/button stay usable",
          selected["radio"] and selected["check"] and selected["button"], selected)

    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"[{label}] no horizontal overflow", overflow <= 0, f"overflow={overflow}")
    check(f"[{label}] no page errors", not errors, errors)
    ctx.close()


def run_queue_combo(browser, env, width, height, dark):
    label = f"{width}px {'dark' if dark else 'light'} queue"
    mobile = width <= 767
    ctx = browser.new_context(
        viewport={"width": width, "height": height}, has_touch=mobile,
        bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                      "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    page.wait_for_timeout(600)
    page.fill(".composer__ta", "first message for the queue")
    page.keyboard.press("Enter")
    page.wait_for_selector(".bubble--stream", timeout=8000)
    page.fill(".composer__ta", "second message queued while streaming")
    page.keyboard.press("Enter")
    page.wait_for_selector(".queued-row", timeout=8000)
    page.wait_for_timeout(200)
    items = boxes(page, ".queued-row__btn")
    if mobile:
        bad = [x for x in items if x["w"] < FLOOR or x["h"] < FLOOR or x["clipped"]]
        check(f"[{label}] queued-row buttons >= {FLOOR}x{FLOOR} (n={len(items)})",
              len(items) >= 2 and not bad, bad or items)
        shot(page, "controls-queue", width, dark)
    else:
        check(f"[{label}] desktop queued-row buttons stay compact 26px",
              len(items) >= 2 and all(abs(x["h"] - 26) <= 2 for x in items), items)
    # Cancel the real queued row via its ✕ button.
    page.locator(".queued-row button", has_text="✕").first.click()
    page.wait_for_function("!document.querySelector('.queued-row')", timeout=8000)
    check(f"[{label}] queued ✕ removes the queued row",
          page.locator(".queued-row").count() == 0)
    # Let the streaming turn settle before the next combo reuses the account.
    try:
        page.wait_for_function(
            "!document.querySelector('.bubble--stream')", timeout=12000)
    except Exception:
        pass
    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"[{label}] no horizontal overflow", overflow <= 0, f"overflow={overflow}")
    check(f"[{label}] no page errors", not errors, errors)
    ctx.close()


env = Env(seed=seed, steps=[{"role": "assistant", "content": "Received."}]).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for dark in (False, True):
            run_combo(browser, env, 375, 812, dark, screenshot=True)
            run_combo(browser, env, 1280, 800, dark, screenshot=True)
        run_combo(browser, env, 320, 568, False, screenshot=False)
        browser.close()
finally:
    env.stop()

qenv = Env(steps=[{"role": "assistant", "content": "Slow reply."}] * 4,
           stream_delay=2.5).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        run_queue_combo(browser, qenv, 375, 812, False)
        run_queue_combo(browser, qenv, 375, 812, True)
        run_queue_combo(browser, qenv, 320, 568, False)
        run_queue_combo(browser, qenv, 1280, 800, False)
        browser.close()
finally:
    qenv.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
