"""GitHub #18: typed reasoning and reply blocks survive reconnect and Stop."""

from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

INVALID_ARGUMENTS = '{"path": broken, ' + " " * 120 + '"content": incomplete'
STEPS = [
    {"reasoning_content": "Consider the requirement and check the evidence. " * 10,
     "content": "A partial answer should survive Stop. " * 20},
    {"tool_calls": [{"name": "fs.write", "arguments": INVALID_ARGUMENTS,
                     "fragment_arguments": True}]},
    {"content": "Recovered."},
]


def seed(store, uid, chat_id):
    """Avoid the first-meeting turn consuming a scripted response."""
    store.claim_greeting(uid)
    # Leave room for both scripted turns. A summary request between Stop
    # and the next prompt would consume the fake tool response.
    store.settings_put(uid, {"context_window": 32768})


def main(width, theme, browser):
    env = Env(seed=seed, steps=STEPS, stream_delay=0.085, chunk=16).start()
    ctx = browser.new_context(viewport={"width": width, "height": 812}, service_workers="block")
    ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
    ctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
    page = ctx.new_page()
    try:
        page.goto(env.base)
        box = page.locator(".composer__ta")
        box.fill("Stream the answer.")
        box.press("Enter")
        grp = page.locator("details.actgroup").last
        grp.wait_for(timeout=2000)
        assert not page.locator(".chat__inner > details.think--stream").count()
        assert not page.locator(".bubble--think.bubble--stream").count()
        grp.locator("> summary").click()
        live = grp.locator("details.think--stream")
        live.wait_for(timeout=2000)
        live.locator("summary").click()
        page.wait_for_function(
            "() => /Thinking · [1-9]/.test(document.querySelector('.think--stream summary')?.textContent)")
        assert "Consider" in live.locator("pre").inner_text()
        page.screenshot(path=f"shots/blocks-{width}-{theme}-reasoning.png")
        page.reload()
        grp = page.locator("details.actgroup").last
        grp.wait_for(timeout=2000)
        grp.locator("> summary").click()
        grp.locator("details.think--stream").wait_for(timeout=2000)
        second = ctx.new_page()
        second.goto(env.base)
        sgrp = second.locator("details.actgroup").last
        sgrp.wait_for(timeout=2000)
        sgrp.locator("> summary").click()
        sgrp.locator("details.think--stream").wait_for(timeout=2000)
        print(f"PASS {width}px {theme}: live reasoning and both reconnect paths")
        provisional = page.locator(".bubble--stream")
        provisional.wait_for(timeout=6000)
        page.screenshot(path=f"shots/blocks-{width}-{theme}-reply.png")
        page.get_by_role("button", name="Stop the running turn").click()
        page.get_by_text("Partial reply", exact=True).wait_for()
        page.get_by_text("Stopped.", exact=True).wait_for()
        page.screenshot(path=f"shots/blocks-{width}-{theme}-stop.png")
        rows = env.store.events_after(env.chat, 0)
        saved = next(e["payload"] for e in rows if e["type"] == "thinking")
        assert saved["words"] == len(saved["text"].split()) and saved["ms"] > 0
        assert not any(e["type"].startswith("block_") for e in rows)
        print(f"PASS {width}px {theme}: Stop preserves partial text and saved timing")
        box.fill("Try the tool.")
        box.press("Enter")
        tgrp = page.locator("details.actgroup").last
        tgrp.wait_for(timeout=2000)
        page.wait_for_function(
            "() => !!document.querySelector('details.actgroup .tool--stream')")
        assert not page.locator(".chat__inner > .tool--stream").count()
        tgrp.locator("> summary").click()
        tool = tgrp.locator(".tool--stream")
        tool.wait_for(timeout=2000)
        assert "Preparing fs.write" in tool.locator("summary").inner_text()
        tool.locator("summary").click()
        page.screenshot(path=f"shots/blocks-{width}-{theme}-tool.png")
        page.get_by_text("Recovered.", exact=True).wait_for()
        rows = env.store.events_after(env.chat, 0)
        defect = next(e for e in rows if e["type"] == "tool_call")
        assert defect["payload"]["invalid_arguments"] == INVALID_ARGUMENTS
        result = next(e for e in rows if e["type"] == "tool_result")
        assert not result["payload"]["ok"]
        print(f"PASS {width}px {theme}: malformed arguments fail visibly")
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    Path("shots").mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        main(1280, "light", browser)
        main(375, "dark", browser)
        browser.close()
