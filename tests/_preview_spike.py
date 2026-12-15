"""Playwright prototype runtime for trusted offline HTML fixtures, outside the app."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import re
from types import MappingProxyType

_PARENT = "https://viewer.invalid/"
_ROOT = "https://artifact.invalid/"
_ENTRY = "index.html"
# Prototype allowlist only; deliberately narrower than server/file_preview.py
# classify_file() / _IMAGE_MIMES and must be reconciled before #187 review.
_TYPES = {
    "js": "text/javascript",
    "css": "text/css",
    "png": "image/png",
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "webp": "image/webp",
}
_DOCUMENT = (
    "sandbox allow-scripts; default-src 'none'; "
    f"script-src 'unsafe-inline' {_ROOT}; style-src 'unsafe-inline' {_ROOT}; "
    f"img-src data: {_ROOT}; font-src {_ROOT}; "
    f"frame-ancestors {_PARENT}; base-uri 'none'; form-action 'none'; worker-src 'none'"
)
_PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
_SHELL = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1">'
    "<title>Preview shell</title>"
    "<style>html,body{margin:0;padding:0;height:100%}iframe{border:0;width:100%;height:100%;display:block}</style>"
    "</head><body>"
    f'<iframe title="Preview of HTML artifact" sandbox="allow-scripts" allow="" src="{_ROOT}{_ENTRY}"></iframe>'
    "</body></html>"
)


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


@dataclass
class FixtureSession:
    frame: object
    page: object
    served: set[str] = field(default_factory=set)
    aborted: list[tuple[str, str]] = field(default_factory=list)
    cors_headers: dict[str, str | None] = field(default_factory=dict)
    external_requests: list[str] = field(default_factory=list)


def make_responder(bundle: Bundle, session: FixtureSession, extra_handler=None):
    """Build the route callback (exposed for direct unit checks on deny branches)."""

    def respond(route):
        request = route.request
        if request.method != "GET":
            session.aborted.append(("method", request.url))
            return route.abort()
        if request.url == _PARENT and request.is_navigation_request() and not request.frame.parent_frame:
            return route.fulfill(
                content_type="text/html",
                body=_SHELL,
                headers={"Content-Security-Policy": f"default-src 'none'; style-src 'unsafe-inline'; frame-src {_ROOT}"},
            )
        if extra_handler is not None and not request.url.startswith(_ROOT):
            session.external_requests.append(request.url)
            return extra_handler(route)
        if request.url not in bundle.assets or not request.frame.parent_frame:
            session.aborted.append(("scope", request.url))
            return route.abort()
        mime, data = bundle.assets[request.url]
        if request.is_navigation_request() != (mime == "text/html"):
            session.aborted.append(("nav-mime", request.url))
            return route.abort()
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
        }
        rel = request.url.removeprefix(_ROOT)
        if mime == "text/html":
            headers["Content-Security-Policy"] = _DOCUMENT
            headers["Permissions-Policy"] = _PERMISSIONS_POLICY
            session.cors_headers[rel] = None
        else:
            # Fixture-only: opaque origins use anonymous CORS for script/font imports.
            # Never attach wildcard CORS to authenticated per-user workspace routes.
            if request.resource_type in ("script", "font"):
                headers["Access-Control-Allow-Origin"] = "*"
                session.cors_headers[rel] = "*"
            else:
                session.cors_headers[rel] = None
        session.served.add(rel)
        return route.fulfill(content_type=mime, body=data, headers=headers)

    return respond


@contextmanager
def open_fixture(browser, bundle: Bundle, *, viewport=None, color_scheme: str = "light",
                 offline: bool = False, extra_handler=None):
    """Yield a FixtureSession in an isolated browser context and destroy it on exit."""
    ctx_opts = {"offline": offline, "service_workers": "block", "accept_downloads": False,
                "color_scheme": color_scheme}
    if viewport is not None:
        ctx_opts["viewport"] = viewport
    context = browser.new_context(**ctx_opts)
    session = FixtureSession(frame=None, page=None)
    respond = make_responder(bundle, session, extra_handler=extra_handler)
    try:
        context.route("**/*", respond)
        page = context.new_page()
        session.page = page
        page.goto(_PARENT)
        frame = page.frame(url=_ROOT + _ENTRY)
        if frame is None:
            raise RuntimeError("fixture did not load")
        session.frame = frame
        yield session
    finally:
        context.close()
