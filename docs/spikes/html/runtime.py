"""Offline Playwright prototype for trusted HTML fixtures, outside the app."""
from contextlib import contextmanager
import re
from types import MappingProxyType

_PARENT = "https://viewer.invalid/"
_ROOT = "https://artifact.invalid/"
_ENTRY = "index.html"
_TYPES = {"js": "text/javascript", "css": "text/css", "png": "image/png",
          "jpeg": "image/jpeg", "jpg": "image/jpeg", "webp": "image/webp",
          "woff": "font/woff", "woff2": "font/woff2"}
_DOCUMENT = (
    "sandbox allow-scripts; default-src 'none'; "
    f"script-src 'unsafe-inline' {_ROOT}; style-src 'unsafe-inline' {_ROOT}; "
    f"img-src data: {_ROOT}; font-src {_ROOT}; "
    f"frame-ancestors {_PARENT}; base-uri 'none'; form-action 'none'; worker-src 'none'"
)
_SHELL = f'<iframe sandbox="allow-scripts" src="{_ROOT}{_ENTRY}"></iframe>'


class Bundle:
    """One explicit set of bytes. No path resolution or filesystem access."""

    def __init__(self, files):
        if _ENTRY not in files:
            raise ValueError("missing index.html")
        assets = {}
        for path, data in files.items():
            if not re.fullmatch(r"(?:[A-Za-z0-9_-][A-Za-z0-9._-]*/)*[A-Za-z0-9_-][A-Za-z0-9._-]*", path):
                raise ValueError("expected a relative fixture path")
            _, dot, suffix = path.rpartition(".")
            mime = "text/html" if path == _ENTRY else _TYPES.get(suffix if dot else "")
            if not mime or not isinstance(data, bytes):
                raise ValueError("unsupported asset or content")
            assets[_ROOT + path] = (mime, data)
        self.assets = MappingProxyType(assets)


@contextmanager
def open_fixture(browser, bundle):
    """Yield a separate frame and the names served. Destroy the context on exit."""
    context = browser.new_context(offline=True, service_workers="block", accept_downloads=False)
    served = set()

    def respond(route):
        request = route.request
        if request.method != "GET":
            return route.abort()
        if request.url == _PARENT and request.is_navigation_request() and not request.frame.parent_frame:
            return route.fulfill(content_type="text/html", body=_SHELL, headers={
                "Content-Security-Policy": f"default-src 'none'; frame-src {_ROOT}"})
        if request.url not in bundle.assets or not request.frame.parent_frame:
            return route.abort()
        mime, data = bundle.assets[request.url]
        if request.is_navigation_request() != (mime == "text/html"):
            return route.abort()
        headers = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                   "Cache-Control": "no-store"}
        if mime == "text/html":
            headers["Content-Security-Policy"] = _DOCUMENT
        else:
            # Opaque origins use anonymous CORS for fonts and module imports.
            headers["Access-Control-Allow-Origin"] = "*"
        served.add(request.url.removeprefix(_ROOT))
        return route.fulfill(content_type=mime, body=data, headers=headers)

    try:
        context.route("**/*", respond)
        page = context.new_page()
        page.goto(_PARENT)
        frame = page.frame(url=_ROOT + _ENTRY)
        if frame is None:
            raise RuntimeError("fixture did not load")
        yield frame, served
    finally:
        context.close()
