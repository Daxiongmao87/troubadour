"""Offline HTML preview prototype checks (#186), wired into tests/run_all.py."""
from __future__ import annotations

import base64
import os
from pathlib import Path
import sys
from unittest.mock import Mock

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _preview_spike import _ROOT, Bundle, FixtureSession, make_responder, open_fixture  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    suffix = f" {str(detail)[:160]}" if detail else ""
    print(f"{'PASS' if ok else 'FAIL'} {name}{suffix}")


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8A"
    "AQUBAScY42YAAAAASUVORK5CYII=")


def _doc(head_extra: bytes, body_extra: bytes) -> bytes:
    return (
        b'<!doctype html><html lang="en"><head><meta charset="utf-8">'
        b'<meta name="viewport" content="width=device-width,initial-scale=1">'
        b"<title>Artifact fixture</title>"
        + head_extra
        + b"</head><body>"
        b'<button type="button">Draw</button>'
        b'<span id="status" role="status" aria-live="polite">Ready</span>'
        b'<canvas width="2" height="2"></canvas>'
        + body_extra
        + b"</body></html>"
    )


SCRIPT = b"""
document.querySelector('button').onclick = e => {
    const ctx = document.querySelector('canvas').getContext('2d');
    ctx.fillStyle = '#ef4400';
    ctx.fillRect(0, 0, 1, 1);
    e.target.textContent = 'Drawn';
    document.getElementById('status').textContent = 'Drawn';
};
"""
MODULE_SCRIPT = b"""
document.documentElement.dataset.moduleLoaded = 'yes';
"""
CSS = b"""
body { margin: 8px; font-family: sans-serif; }
button { color: rgb(10, 20, 30); }
@media (prefers-color-scheme: dark) {
    body { background: #111; color: #eee; }
}
"""
INLINE = {
    "index.html": _doc(
        b"<style>" + CSS + b"</style>",
        b"<script>" + SCRIPT + b"</script>",
    )
}
# Uses dot-segment relative references (./ and sub/../) and an ES module import.
MULTI = {
    "index.html": _doc(
        b'<link rel="stylesheet" href="assets/theme.css">',
        b'<img alt="pixel" src="sub/../assets/pixel.png">'
        b'<script src="./assets/draw.js"></script>'
        b'<script type="module" src="./assets/mod.js"></script>',
    ),
    "assets/theme.css": CSS,
    "assets/draw.js": SCRIPT,
    "assets/mod.js": MODULE_SCRIPT,
    "assets/pixel.png": PNG,
}


def check_bundle_validation() -> None:
    bad_paths = (
        "../index.html", "assets/../secret.txt", "/absolute.js", "x//y.css",
        "a\\b.png", "assets/./a.js", "a%2fb.js", "x?y.js", "b#c.js",
        "extra.html", "js", "assets/doc.pdf",
    )
    bad_ok = True
    bad_detail = ""
    for path in bad_paths:
        try:
            Bundle({**INLINE, path: b""})
            bad_ok = False
            bad_detail = f"accepted {path!r}"
            break
        except ValueError:
            pass
    check("bundle rejects traversal, middle-traversal, special chars, and disallowed types",
          bad_ok, bad_detail)

    missing_entry_ok = False
    try:
        Bundle({"assets/a.js": b""})
    except ValueError as exc:
        missing_entry_ok = "missing index.html" in str(exc)
    check("bundle rejects missing index.html entry", missing_entry_ok)

    non_bytes_ok = False
    try:
        Bundle({"index.html": "not-bytes"})
    except ValueError as exc:
        non_bytes_ok = "unsupported asset or content" in str(exc)
    check("bundle rejects non-bytes payload", non_bytes_ok)

    allowed = Bundle({
        "index.html": b"ok",
        "a.js": b"1", "b.css": b"2", "c.png": b"3",
        "d.jpeg": b"4", "e.jpg": b"5", "f.webp": b"6",
    })
    check("bundle accepts all documented fixture media types", len(allowed.assets) == 7)


def check_method_guard_unit() -> None:
    session = FixtureSession(frame=None, page=None)
    respond = make_responder(Bundle(INLINE), session)
    route = Mock()
    route.request.method = "POST"
    route.request.url = _ROOT + "index.html"
    respond(route)
    check("route responder rejects non-GET requests directly",
          route.abort.called and ("method", _ROOT + "index.html") in session.aborted,
          repr(session.aborted))


def main() -> int:
    check_bundle_validation()
    check_method_guard_unit()

    shot_dir = Path(os.environ["TB_SHOT_DIR"]) if os.environ.get("TB_SHOT_DIR") else None
    if shot_dir:
        shot_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as api:
        browser = api.chromium.launch()
        try:
            # 1. Desktop light (mouse click) + Mobile dark 375x812 (keyboard Enter)
            cases = [
                ("inline", INLINE, {"width": 1280, "height": 800}, "light", "click"),
                ("inline-mobile-dark", INLINE, {"width": 375, "height": 812}, "dark", "keyboard"),
                ("relative-desktop", MULTI, {"width": 1280, "height": 800}, "light", "click"),
                ("relative-mobile-dark", MULTI, {"width": 375, "height": 812}, "dark", "keyboard"),
            ]
            for label, files, vp, scheme, mode in cases:
                with open_fixture(browser, Bundle(files), viewport=vp, color_scheme=scheme) as sess:
                    frame = sess.frame
                    shell_ok = sess.page.evaluate(
                        "() => { const f = document.querySelector('iframe');"
                        " return Boolean(f && f.title === 'Preview of HTML artifact' && f.getAttribute('allow') === ''); }"
                    )
                    origin_ok = frame.evaluate("self.origin") == "null"
                    color_ok = frame.locator("button").evaluate(
                        "el => getComputedStyle(el).color") == "rgb(10, 20, 30)"
                    btn = frame.get_by_role("button", name="Draw")
                    if mode == "keyboard":
                        btn.focus()
                        sess.page.keyboard.press("Enter")
                    else:
                        btn.click()
                    text_ok = frame.locator("button").inner_text() == "Drawn"
                    live_ok = frame.locator("#status").inner_text() == "Drawn"
                    pixel_ok = frame.locator("canvas").evaluate(
                        "el => el.getContext('2d').getImageData(0,0,1,1).data[0]") == 239
                    overflow_ok = frame.evaluate(
                        "document.documentElement.scrollWidth <= window.innerWidth")
                    extra_ok = True
                    if files is MULTI:
                        img_w = frame.locator("img").evaluate("el => el.naturalWidth")
                        mod_ok = frame.evaluate("document.documentElement.dataset.moduleLoaded") == "yes"
                        cors_ok = (sess.cors_headers.get("assets/draw.js") == "*"
                                   and sess.cors_headers.get("assets/mod.js") == "*"
                                   and sess.cors_headers.get("assets/theme.css") is None
                                   and sess.cors_headers.get("assets/pixel.png") is None)
                        extra_ok = (img_w == 1 and mod_ok and cors_ok)
                    served_ok = sess.served == set(files)
                    if shot_dir:
                        sess.page.screenshot(path=str(shot_dir / f"preview-{label}.png"))
                closed_ok = not browser.contexts
                check(f"{label} ({vp['width']}x{vp['height']} {scheme}, {mode})",
                      shell_ok and origin_ok and color_ok and text_ok and live_ok
                      and pixel_ok and overflow_ok and extra_ok and served_ok and closed_ok,
                      f"shell={shell_ok} orig={origin_ok} color={color_ok} text={text_ok} "
                      f"live={live_ok} px={pixel_ok} ov={overflow_ok} extra={extra_ok} "
                      f"served={sess.served}")

            # 2. Live policy test (offline=False + real mock external PNG handler):
            # proves CSP blocks external images and route handler aborts stale bundle assets.
            missing = {
                "index.html": _doc(
                    b"",
                    b'<img alt="stale" src="assets/pixel.png">'
                    b'<img alt="ext" src="https://external.invalid/image.png">',
                )
            }

            def fulfill_external(route):
                return route.fulfill(content_type="image/png", body=PNG)

            with open_fixture(browser, Bundle(missing), offline=False,
                              extra_handler=fulfill_external) as sess:
                frame = sess.frame
                sess.page.wait_for_load_state("networkidle")
                imgs = frame.locator("img").evaluate_all(
                    "els => els.map(el => ({src: el.getAttribute('src'), complete: el.complete, w: el.naturalWidth}))"
                )
                exact_imgs = (
                    len(imgs) == 2
                    and imgs[0]["src"] == "assets/pixel.png" and imgs[0]["complete"] and imgs[0]["w"] == 0
                    and imgs[1]["src"] == "https://external.invalid/image.png"
                    and imgs[1]["complete"] and imgs[1]["w"] == 0
                )
                stale_aborted = ("scope", _ROOT + "assets/pixel.png") in sess.aborted
                ext_blocked_by_csp = not sess.external_requests
                check("CSP blocks external image even when handler would serve it, and route aborts stale asset",
                      sess.served == {"index.html"} and exact_imgs and stale_aborted and ext_blocked_by_csp,
                      f"imgs={imgs} aborted={sess.aborted} ext={sess.external_requests}")

                # Direct AC 4 negative assertions inside the opaque-origin frame
                iso = frame.evaluate("""async () => {
                    let parentBlocked = false;
                    try { void window.parent.document.title; } catch (e) { parentBlocked = true; }
                    let cookieBlocked = false;
                    try { void document.cookie; } catch (e) { cookieBlocked = true; }
                    let fetchBlocked = false;
                    try { await fetch('https://artifact.invalid/index.html'); } catch (e) { fetchBlocked = true; }
                    let postBlocked = false;
                    try { await fetch('https://artifact.invalid/index.html', {method: 'POST'}); } catch (e) { postBlocked = true; }
                    return {parentBlocked, cookieBlocked, fetchBlocked, postBlocked};
                }""")
                check("opaque-origin frame blocks parent.document, document.cookie, and fetch/POST",
                      all(iso.values()), repr(iso))

            # 3. Navigation/MIME mismatch guard (both directions) + top-frame artifact navigation
            nav_mismatch = {
                "index.html": _doc(
                    b"",
                    b'<script src="index.html"></script>',
                ),
                "assets/draw.js": SCRIPT,
            }
            with open_fixture(browser, Bundle(nav_mismatch), offline=False) as sess:
                sess.page.wait_for_load_state("networkidle")
                nav_to_js_failed = False
                try:
                    sess.frame.goto(_ROOT + "assets/draw.js")
                except Exception:
                    nav_to_js_failed = True
                nav_aborts = {u for reason, u in sess.aborted if reason == "nav-mime"}
                check("route handler refuses HTML as subresource and non-HTML as frame navigation",
                      nav_to_js_failed
                      and sess.served == {"index.html"}
                      and (_ROOT + "index.html") in nav_aborts
                      and (_ROOT + "assets/draw.js") in nav_aborts,
                      repr(sess.aborted))

                # Attempt top-frame navigation directly to the artifact URL
                top_aborted = False
                try:
                    sess.page.goto(_ROOT + "index.html")
                except Exception:
                    top_aborted = True
                check("top-frame navigation directly to artifact URL is refused",
                      top_aborted and ("scope", _ROOT + "index.html") in sess.aborted,
                      repr(sess.aborted))
        finally:
            browser.close()

    fails = [name for name, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
