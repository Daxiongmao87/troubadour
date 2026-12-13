"""Exercise only the bundled, trusted fixtures. Never accepts an input path."""
import base64

from playwright.sync_api import sync_playwright

from runtime import Bundle, open_fixture

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8A"
    "AQUBAScY42YAAAAASUVORK5CYII=")
BODY = b'<button>Draw</button><canvas></canvas>'
SCRIPT = b"""
document.querySelector('button').onclick = e => {
    const ctx = document.querySelector('canvas').getContext('2d');
    ctx.fillStyle = '#ef4400';
    ctx.fillRect(0, 0, 1, 1);
    e.target.textContent = 'Drawn';
};
"""
CSS = b'button { color: rgb(10, 20, 30) }'
INLINE = {"index.html": BODY + b"<style>" + CSS + b"</style><script>" + SCRIPT + b"</script>"}
MULTI = {
    "index.html": BODY + b'<link rel="stylesheet" href="assets/theme.css">'
    b'<img src="assets/pixel.png"><script src="assets/draw.js"></script>',
    "assets/theme.css": CSS,
    "assets/draw.js": SCRIPT,
    "assets/pixel.png": PNG,
}


def check():
    for path in ("../index.html", "/absolute.js", "x//y.css", "a\\b.png",
                 "assets/./a.js", "a%2fb.js", "x?y.js", "b#c.js", "extra.html", "js"):
        try:
            Bundle({**INLINE, path: b""})
        except ValueError:
            continue
        raise AssertionError(path)
    print("PASS bundle naming and entry point restrictions")
    with sync_playwright() as api:
        browser = api.chromium.launch()
        try:
            for name, files in (("inline", INLINE), ("relative", MULTI)):
                with open_fixture(browser, Bundle(files)) as (frame, served):
                    assert frame.evaluate("self.origin") == "null"
                    assert frame.locator("button").evaluate(
                        "el => getComputedStyle(el).color") == "rgb(10, 20, 30)"
                    frame.get_by_role("button", name="Draw").click()
                    assert frame.locator("button").inner_text() == "Drawn"
                    assert frame.locator("canvas").evaluate(
                        "el => el.getContext('2d').getImageData(0,0,1,1).data[0]") == 239
                    if name == "relative":
                        assert frame.locator("img").evaluate("el => el.naturalWidth") == 1
                    assert served == set(files), served
                assert not browser.contexts
                print("PASS", name, "opaque origin, style, interaction, canvas, exact assets and close")
            missing = {"index.html": b'<img src="assets/pixel.png"><img src="https://example.invalid/image.png">'}
            with open_fixture(browser, Bundle(missing)) as (frame, served):
                assert served == {"index.html"}
                assert frame.locator("img").evaluate_all(
                    "els => els.every(el => el.complete && !el.naturalWidth)")
            print("PASS fresh context has no previous assets or external images")
        finally:
            browser.close()


if __name__ == "__main__":
    check()
