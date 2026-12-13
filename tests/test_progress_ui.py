"""Mixed model responses survive the live-to-history transition (#189)."""
from pathlib import Path
import sys

from journey_kit import Env
from playwright.sync_api import sync_playwright


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "android" / "qa"))
from round_prose import PROBE  # noqa: E402


def seed(store, uid, chat):
    store.claim_greeting(uid)
    store.settings_put(uid, {"context_window": 32768})


def run(browser, width, dark):
    call = {"name": "chat.list", "arguments": "{}" + " " * 6, "fragment_arguments": True}
    steps = [{"content": "**First**", "tool_calls": [call]},
             {"content": "Second", "tool_calls": [call]},
             {"content": "Complete."}]
    env = Env(seed=seed,
              steps=steps, stream_delay=0.12, chunk=1).start()
    ctx = browser.new_context(viewport={"width": width, "height": 812}, service_workers="block")
    ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
    ctx.add_init_script(f"localStorage.setItem('tb-theme', '{'dark' if dark else 'light'}')")
    page = ctx.new_page()

    def inspect(stage):
        page.locator(".bubble--agent:not(.bubble--stream) .b__meta .copybtn").last.wait_for(timeout=10000)
        result = page.locator(".chat__inner > .bubble--agent, .chat__inner > .actgroup").evaluate_all(
            """rows => rows.map(n => n.matches('details') ? 'tools' : n.querySelector('.b__body').innerText)""")
        assert result == ["First", "tools", "Second", "tools", "Complete."], result
        assert page.locator(".actgroup[open]").count() == 0
        page.evaluate("window.copyBlock = text => window.copied = text")
        page.locator(".bubble--agent .b__meta .copybtn").last.click()
        assert page.evaluate("window.copied") == "**First**\n\nSecond\n\nComplete."
        page.locator(".actgroup > summary").first.press("Enter")
        assert page.locator(".actgroup[open]").count() == 1
        page.screenshot(path=f"shots/progress-{width}-{dark}-{stage}.png")
        print("PASS", width, dark, stage, "ordered prose, keyboard expansion, turn copy")

    try:
        page.goto(env.base)
        box = page.locator(".composer__ta")
        box.fill("Inspect")
        box.press("Enter")
        page.locator(".bubble--progress").first.wait_for(timeout=10000)
        if dark:
            page.reload()
        inspect("live")
        page.reload()
        inspect("history")
        result = page.evaluate(PROBE)
        assert len(result) == 4 and all(result.values()), result
        print("PASS", width, dark, "J13-E30 browser probe", result)
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    Path("shots").mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for size in (1280, 375):
            for theme in (False, True):
                run(browser, size, theme)
        browser.close()
