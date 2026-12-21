"""A small DevTools client for the app's WebView page.

Playwright's connect_over_cdp attaches at the browser level, which an Android
WebView's DevTools endpoint does not support (measured on the Android 14
emulator's WebView, Chrome 113: /json/version and /json/list answer, the
browser-level attach does not). The page target in /json/list does accept a
plain DevTools websocket, so this drives it directly with Runtime and Input.

Selectors are CSS, plus the one Playwright form the harness uses:
``css:has-text('words')`` (the element's text contains the words). A comma
list matches if any part does.
"""
from __future__ import annotations

import json
import re
import time
import urllib.request

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

_HAS_TEXT = re.compile(r"^(.*?):has-text\('(.*)'\)$")


def _parts(selector: str) -> list[tuple[str, str | None]]:
    out = []
    for part in [p.strip() for p in selector.split(",")]:
        m = _HAS_TEXT.match(part)
        out.append((m.group(1), m.group(2)) if m else (part, None))
    return out


class Page:
    """The one page the WebView shows, driven over its DevTools socket."""

    def __init__(self, port: int = 9222, timeout: float = 30.0, forward=lambda: None):
        self.port, self.timeout, self.forward = port, timeout, forward
        self._open()

    def _open(self) -> None:
        """(Re)attach to the WebView's page: it may have reloaded, which closes
        the old target's socket and gives the page a new one. adb forgets its
        forwards whenever its connection to the device drops, which a loaded
        host causes while the app runs on, so each try sets it up again.
        The forward names one process: a page lost to a crash stays lost."""
        port, timeout = self.port, self.timeout
        end = time.time() + timeout
        target = None
        while time.time() < end and target is None:
            self.forward()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as r:
                    pages = [t for t in json.load(r) if t.get("type") == "page"]
                target = pages[0] if pages else None
            except OSError:
                pass
            if target is None:
                time.sleep(1)
        if target is None:
            raise RuntimeError("the app's WebView lists no page")
        self.ws = connect(target["webSocketDebuggerUrl"], max_size=None,
                          open_timeout=15)
        self._id = 0

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass

    def _call(self, method: str, **params):
        for attempt in range(3):
            try:
                self._id += 1
                my = self._id
                self.ws.send(json.dumps({"id": my, "method": method, "params": params}))
                while True:
                    msg = json.loads(self.ws.recv(timeout=60))
                    if msg.get("id") == my:
                        if "error" in msg:
                            raise RuntimeError(f"{method}: {msg['error']}")
                        return msg.get("result", {})
            except (ConnectionClosed, OSError):
                if attempt == 2:
                    raise
                time.sleep(1.5)             # the page is reloading: reattach
                self._open()
        raise RuntimeError("unreachable")

    def evaluate(self, expression: str):
        """Run an expression (awaiting a promise) and return its value."""
        r = self._call("Runtime.evaluate", expression=expression,
                       awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in r:
            d = r["exceptionDetails"]
            why = ((d.get("exception") or {}).get("description")
                   or (d.get("exception") or {}).get("value") or d.get("text", "evaluation failed"))
            raise RuntimeError(f"the page threw: {str(why)[:300]}")
        return r.get("result", {}).get("value")

    def _find_js(self, selector: str) -> str:
        return ("(() => { const out = [];"
                f" for (const [css, text] of {json.dumps(_parts(selector))}) {{"
                "   for (const n of document.querySelectorAll(css)) {"
                "     if (text === null || (n.textContent || '').includes(text)) out.push(n);"
                " } } return out; })()")

    def count(self, selector: str) -> int:
        return int(self.evaluate(f"{self._find_js(selector)}.length"))

    def has(self, selector: str, timeout: float = 30.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            try:
                if self.count(selector) > 0:
                    return True
            except RuntimeError:
                pass
            time.sleep(0.5)
        return False

    def text(self, selector: str) -> str:
        return self.evaluate(f"(({self._find_js(selector)})[0] || {{}}).textContent || ''")

    def click(self, selector: str) -> None:
        if not self.evaluate(f"(() => {{ const n = ({self._find_js(selector)})[0];"
                             " if (!n) return false; n.click(); return true; })()"):
            raise RuntimeError(f"nothing to click for {selector}")

    def fill(self, selector: str, value: str) -> None:
        """Focus the field, clear it, and type the value as real key input."""
        self.evaluate(f"(() => {{ const n = ({self._find_js(selector)})[0];"
                      " n.focus(); n.value = ''; n.dispatchEvent(new Event('input',"
                      " {bubbles: true})); })()")
        self._call("Input.insertText", text=value)

    def press_enter(self) -> None:
        for kind in ("keyDown", "keyUp"):
            self._call("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter",
                       windowsVirtualKeyCode=13, nativeVirtualKeyCode=13,
                       **({"text": "\r"} if kind == "keyDown" else {}))

    def wait_for(self, expression: str, timeout: float = 30.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            try:
                if self.evaluate(expression):
                    return True
            except RuntimeError:
                pass
            time.sleep(0.5)
        return False

    def visible_document(self, origin: str, selector: str) -> float | None:
        """Return the loaded document's time origin while a control is visible."""
        try:
            return self.evaluate(f"""
                document.readyState === "complete" && location.origin === {json.dumps(origin)} &&
                Array.from(document.querySelectorAll({json.dumps(selector)})).some(el => {{
                    const b = el.getBoundingClientRect();
                    if (!b.width || !b.height || document.hidden) return false;
                    for (let n = el; n; n = n.parentElement) {{
                        const style = getComputedStyle(n);
                        if (style.visibility !== 'visible' || Number(style.opacity) === 0) return false;
                    }}
                    return el.contains(document.elementFromPoint(b.x+b.width/2, b.y+b.height/2));
                }}) ? performance.timeOrigin : null
            """)
        except RuntimeError:  # WebView can navigate while probing.
            return None
