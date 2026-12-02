"""Request-origin checks, security headers and attempt throttling.

The session cookie is the only credential, so the server must know where a
request came from. Three small defences live here, all dependency-free:

* :class:`SecurityMiddleware` (pure ASGI, so one class covers HTTP and
  WebSocket scopes)

  - refuses a state-changing request (POST/PUT/PATCH/DELETE) that a browser
    marks as coming from another origin or site: ``Sec-Fetch-Site`` other
    than ``same-origin``/``none``, or an ``Origin`` that is not this host.
    A request with neither header is a script or curl, not a browser, and
    is not a CSRF vector, so it passes;
  - refuses a WebSocket handshake whose ``Origin`` is not this host
    (cross-site WebSocket hijacking: a WebSocket is not covered by CORS);
  - adds ``nosniff``, a frame policy, a referrer policy and, to the app's
    own pages, a Content-Security-Policy. ``/desktop`` relays noVNC's own
    pages and keeps only the header set that cannot break them.

  "Same-site" is not good enough for an origin check: another port on the
  same host is the same site, and is exactly where a hostile local page
  would live.

* :class:`Throttle`, a sliding-window counter used for password guesses and
  sign-ups.
"""
from __future__ import annotations

import json
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

from . import config

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: The app's own pages: scripts and styles from this origin only; no
#: plugins, no base-tag tricks, no framing by other sites. ``unsafe-inline``
#: is allowed for styles only (the UI sets element styles from script).
APP_CSP = ("default-src 'self'; script-src 'self'; "
           "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
           "media-src 'self' blob:; font-src 'self' data:; "
           "connect-src 'self' ws: wss:; frame-src 'self'; "
           "object-src 'none'; base-uri 'self'; form-action 'self'; "
           "frame-ancestors 'self'")

#: Applied to user-supplied bytes served back (uploads, artifacts): a
#: document that opens one gets an opaque origin and no scripts.
RAW_CSP = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"


def default_headers(path: str) -> dict:
    """The security headers every response carries, as a plain dict.

    Used by :class:`SecurityMiddleware` and by the 500 handler: Starlette
    answers an unhandled exception from ServerErrorMiddleware, which sits
    outside every user middleware, so those responses need them added by hand.
    """
    headers = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "SAMEORIGIN",
               "Referrer-Policy": "same-origin"}
    if not (path == "/desktop" or path.startswith("/desktop/")):
        headers["Content-Security-Policy"] = APP_CSP
    return headers


def _header(scope, name: bytes) -> str:
    for key, value in scope.get("headers", ()):
        if key == name:
            return value.decode("latin-1")
    return ""


def same_origin(origin: str, host: str) -> bool:
    """True when ``origin`` (a URL) names ``host`` or a trusted origin."""
    if not origin or origin == "null":
        return False
    parts = urlsplit(origin)
    if parts.netloc.lower() == host.lower():
        return True
    return origin.rstrip("/").lower() in config.TRUSTED_ORIGINS


def refuses_request(scope) -> str | None:
    """Why this unsafe HTTP request must be refused, or None to let it pass."""
    site = _header(scope, b"sec-fetch-site").lower()
    if site and site not in ("same-origin", "none"):
        return "cross-site request refused"
    origin = _header(scope, b"origin")
    if origin and not same_origin(origin, _header(scope, b"host")):
        return "cross-origin request refused"
    return None


class SecurityMiddleware:
    """Pure ASGI wrapper: origin checks in, security headers out."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind == "websocket":
            origin = _header(scope, b"origin")
            if origin and not same_origin(origin, _header(scope, b"host")):
                await receive()           # the connect event
                await send({"type": "websocket.close", "code": 1008})
                return
        elif kind == "http":
            if scope["method"] in UNSAFE_METHODS:
                why = refuses_request(scope)
                if why:
                    body = json.dumps({"detail": why}).encode()
                    await send({"type": "http.response.start", "status": 403,
                                "headers": [(b"content-type", b"application/json"),
                                            (b"content-length", str(len(body)).encode()),
                                            (b"x-content-type-options", b"nosniff")]})
                    await send({"type": "http.response.body", "body": body})
                    return
            path = scope.get("path", "")

            async def with_headers(message):
                if message["type"] == "http.response.start":
                    headers = message.setdefault("headers", [])
                    have = {k.lower() for k, _ in headers}
                    extra = [(k.lower().encode(), v.encode())
                             for k, v in default_headers(path).items()]
                    headers.extend(h for h in extra if h[0] not in have)
                await send(message)

            await self.app(scope, receive, with_headers)
            return
        await self.app(scope, receive, send)


class Throttle:
    """At most ``limit`` events per ``window_s`` seconds, per key.

    In memory and per process: a restart forgives, which is fine for a
    guess limiter. ``limit <= 0`` disables it. Thread-safe.
    """

    def __init__(self, limit_fn, window_s_fn):
        self._limit, self._window = limit_fn, window_s_fn
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _trim(self, key: str, now: float) -> deque:
        q = self._hits[key]
        while q and now - q[0] > self._window():
            q.popleft()
        if not q:
            self._hits.pop(key, None)
        return q

    def blocked(self, key: str) -> bool:
        """True when ``key`` has used up its allowance in the window."""
        limit = self._limit()
        if limit <= 0:
            return False
        with self._lock:
            return len(self._trim(key, time.monotonic())) >= limit

    def hit(self, key: str) -> None:
        """Record one event against ``key``."""
        if self._limit() <= 0:
            return
        with self._lock:
            now = time.monotonic()
            self._trim(key, now)
            self._hits[key].append(now)

    def clear(self, key: str) -> None:
        """Forget ``key`` (a successful login)."""
        with self._lock:
            self._hits.pop(key, None)


#: One limiter per concern, sized from config at call time so tests and
#: operators can change the numbers without re-importing.
login_failures = Throttle(lambda: config.LOGIN_MAX_FAILURES,
                          lambda: config.LOGIN_WINDOW_S)
signups = Throttle(lambda: config.REGISTER_PER_HOUR, lambda: 3600)
