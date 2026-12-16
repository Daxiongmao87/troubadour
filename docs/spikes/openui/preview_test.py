"""Local modules only. Never fetch from the network or display raw card programs."""
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Inline card test</title>
<link rel="stylesheet" href="/preview.css">
<script type="importmap">{"imports":{
 "@openuidev/lang-core":"/node_modules/@openuidev/lang-core/dist/index.mjs",
 "zod":"/node_modules/zod/index.js",
 "zod/v4":"/node_modules/zod/v4/index.js",
 "zod/v4/core":"/node_modules/zod/v4/core/index.js"
}}</script>
<main aria-label="Reply"></main>
<script type="module">
import {preview} from "./preview.mjs";
window.proposals = [];
window.update = preview(document.querySelector("main"), item => proposals.push(item));
</script></html>"""
BEGIN = 'Before\n```openui\nroot = Card([Text("Project review"),Input("task","Task"),Text("Run'
END = ' tests"),Progress("Done",80),Button("Ask","Check progress")])\n```\nAfter'


def route_local(route):
    url = urlsplit(route.request.url)
    path = (ROOT / url.path.lstrip("/")).resolve()
    if url.netloc != "cards.invalid" or not path.is_relative_to(ROOT):
        route.abort()
    elif url.path == "/":
        route.fulfill(body=PAGE, content_type="text/html")
    elif path.is_file() and path.suffix in (".js", ".mjs", ".css"):
        route.fulfill(path=path, content_type="text/css" if path.suffix == ".css" else "text/javascript")
    else:
        route.fulfill(status=404)


def run(browser, width, theme, shots):
    page = browser.new_page(viewport={"width": width, "height": 800}, has_touch=width == 375,
                            color_scheme=theme, reduced_motion="reduce")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", route_local)
    page.goto("https://cards.invalid/")
    assert page.evaluate("typeof update === 'function'"), errors
    page.evaluate("""raw => {
      for(let i=0;i<=raw.length;i++){
        update(raw.slice(0,i));
        if (/openui|Card\\(|`/.test(document.body.innerText)) throw Error('program flashed');
      }
    }""", BEGIN)
    field = page.get_by_role("textbox", name="Task")
    assert field.is_visible() and page.get_by_text("Run", exact=True).is_visible()
    field.fill("Keep my text")
    page.evaluate("window.first = document.activeElement")
    page.evaluate("""([start,end]) => {
      for(let i=0;i<=end.length;i++){
        update(start+end.slice(0,i));
        if (document.activeElement !== first || first.value !== "Keep my text" ||
            /openui|Card\\(|`/.test(document.body.innerText)) throw Error('lost focus or flashed');
      }
    }""", [BEGIN, END])
    button = page.get_by_role("button", name="Ask")
    assert button.is_disabled() and not page.evaluate("proposals.length")
    page.evaluate("raw => update(raw,true)", BEGIN + END)
    page.evaluate("raw => update(raw,true)", BEGIN + END)
    assert page.evaluate("document.activeElement === first") and field.input_value() == "Keep my text"
    assert page.get_by_role("progressbar", name="Done").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=shots / f"preview-{width}-{theme}.png")
    if width == 375:
        button.tap()
    else:
        page.keyboard.press("Tab")
        assert button.evaluate("e => e === document.activeElement")
        page.keyboard.press("Enter")
    assert page.evaluate("proposals") == [{"kind": "turn", "message": "Check progress"}]
    page.evaluate("raw => update(raw,true)", BEGIN)
    assert not field.count() and "incomplete" in page.inner_text("main").lower()
    page.evaluate("raw => update(raw,true)", BEGIN + END + "\n" + BEGIN + END)
    assert field.count() == 2 and field.first.input_value() == ""
    assert not errors, errors
    page.close()
    print("PASS", width, theme, "stable input, progressive text, action gate and interruption")


if __name__ == "__main__":
    import sys
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch()
        for size in (375, 1280):
            for mode in ("light", "dark"):
                run(browser, size, mode, Path(sys.argv[1] if len(sys.argv) > 1 else tmp))
        browser.close()
