"""gh #322: before and after screenshots of the token pass, for review.

The token pass moves every raw color and size in web/css into tokens.css and
snaps the sizes to the token scale. Colors keep their exact values; a size may
move by a pixel or two where it sat between two steps. This suite draws chat,
Feed, Settings and Projects in light and dark, at desktop and phone width,
twice: once with the stylesheets of the parent commit (served in place of the
current ones, read with ``git show HEAD^1:web/css/<name>``) and once as they
stand. It saves both and a diff image under shots/css-tokens/, and prints the
share of pixels that changed, so a reviewer can see the change rather than
take it on trust. CI keeps the folder as the ``css-token-screenshots`` artifact.

What it asserts: every view draws in both renders (its view root holds
content). It does not fail on a pixel difference, since the snapping is meant
to move a few. Without the parent commit (a shallow checkout, no git), the
before half is reported as SKIP and the after shots are still saved.
"""
from __future__ import annotations

import base64
import subprocess
import sys
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "shots" / "css-tokens"
VIEWS = ("chat", "feed", "settings", "projects")
WIDTHS = {"desktop": (1280, 800), "phone": (390, 844)}
RESULTS: list[bool] = []

DIFF_JS = """async ([a, b]) => {
  const load = (src) => new Promise((ok, bad) => {
    const i = new Image(); i.onload = () => ok(i); i.onerror = bad; i.src = src; });
  const [ia, ib] = await Promise.all([load(a), load(b)]);
  const w = Math.max(ia.width, ib.width), h = Math.max(ia.height, ib.height);
  const px = (img) => { const c = document.createElement('canvas'); c.width = w; c.height = h;
    const x = c.getContext('2d'); x.drawImage(img, 0, 0); return x.getImageData(0, 0, w, h); };
  const da = px(ia), db = px(ib);
  const out = document.createElement('canvas'); out.width = w; out.height = h;
  const ox = out.getContext('2d'); const od = ox.createImageData(w, h);
  let changed = 0;
  for (let p = 0; p < da.data.length; p += 4) {
    const d = Math.abs(da.data[p] - db.data[p]) + Math.abs(da.data[p + 1] - db.data[p + 1])
      + Math.abs(da.data[p + 2] - db.data[p + 2]);
    const g = (da.data[p] + da.data[p + 1] + da.data[p + 2]) / 12;
    if (d > 24) { changed++; od.data.set([255, 0, 80, 255], p); }
    else od.data.set([g, g, g, 255], p);
  }
  ox.putImageData(od, 0, 0);
  return { changed, total: w * h, png: out.toDataURL('image/png') };
}"""


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


def parent_css() -> dict[str, str] | None:
    """The parent commit's stylesheets by file name, or None when it cannot be read."""
    css = {}
    for path in sorted((ROOT / "web" / "css").glob("*.css")):
        got = subprocess.run(["git", "show", f"HEAD^1:web/css/{path.name}"], cwd=ROOT,
                             capture_output=True, text=True)
        if got.returncode != 0:
            return None
        css[path.name] = got.stdout
    return css


def shoot(browser, env, width: str, theme: str, view: str, css: dict | None) -> bytes:
    w, h = WIDTHS[width]
    ctx = browser.new_context(viewport={"width": w, "height": h}, service_workers="block")
    ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
    if css is not None:
        ctx.route("**/css/*.css", lambda route: route.fulfill(
            status=200, content_type="text/css",
            body=css.get(route.request.url.split("?")[0].rsplit("/", 1)[-1], "")))
    page = ctx.new_page()
    page.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
    try:
        page.goto(env.base, wait_until="networkidle")
        page.wait_for_selector(".sidebar", state="attached", timeout=15000)
        page.evaluate(f"nav('{view}')")
        page.wait_for_timeout(900)
        drew = page.evaluate("() => (document.querySelector('main, .main') || document.body)"
                             ".innerText.trim().length")
        check(f"{view} {width} {theme} {'before' if css is not None else 'after'} draws",
              drew > 0, f"{drew} chars")
        page.mouse.move(0, 0)
        return page.screenshot()
    finally:
        ctx.close()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    before_css = parent_css()
    if before_css is None:
        print("SKIP before screenshots [parent commit not available: shallow checkout or no git]")
    env = Env(steps=[{"content": "ok"}] * 4).start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for width in WIDTHS:
                for theme in ("light", "dark"):
                    for view in VIEWS:
                        stem = f"{view}-{width}-{theme}"
                        after = shoot(browser, env, width, theme, view, None)
                        (OUT / f"{stem}-after.png").write_bytes(after)
                        if before_css is None:
                            continue
                        before = shoot(browser, env, width, theme, view, before_css)
                        (OUT / f"{stem}-before.png").write_bytes(before)
                        page = browser.new_page()
                        res = page.evaluate(DIFF_JS, [
                            "data:image/png;base64," + base64.b64encode(before).decode(),
                            "data:image/png;base64," + base64.b64encode(after).decode()])
                        page.close()
                        (OUT / f"{stem}-diff.png").write_bytes(
                            base64.b64decode(res["png"].split(",", 1)[1]))
                        share = 100.0 * res["changed"] / max(res["total"], 1)
                        print(f"INFO {stem}: {res['changed']} px changed ({share:.2f}%)")
            browser.close()
    finally:
        env.stop()
    fails = RESULTS.count(False)
    print(f"TOTAL {len(RESULTS)} FAIL {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
