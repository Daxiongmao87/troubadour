"""Plain-language text for a failed turn (audit U-1).

The engine used to put ``repr(exc)[:400]`` in the chat: a user whose
model endpoint was down read ``LLMError('network error: HTTPConnection
Pool(host='127.0.0.1', port=8199): Max retries exceeded with url: ...``.
:func:`explain` turns the failures a person can act on into one
sentence that says what happened and where to fix it.
:func:`explain_with_action` also carries the explicit UI action, if any.
A short technical tail stays on the line so a bug report still carries
the cause.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from .client import LLMError

#: Characters of the raw message kept as the technical tail.
_TAIL = 120


def _host(base_url: str) -> str:
    """``host:port`` of the configured endpoint, or a generic noun."""
    netloc = urlparse(base_url or "").netloc
    return netloc or "the configured endpoint"


def _tail(raw: str) -> str:
    """The raw message, squashed to one short line."""
    flat = re.sub(r"\s+", " ", raw).strip()
    return flat if len(flat) <= _TAIL else flat[:_TAIL - 1] + "…"


def _network(raw: str, base_url: str) -> str:
    host = _host(base_url)
    low = raw.lower()
    if "refused" in low:
        what = f"{host} refused the connection. Is the model server running?"
    elif "timed out" in low or "timeout" in low:
        what = f"{host} did not answer in time."
    elif "name or service" in low or "nameresolution" in low \
            or "getaddrinfo" in low:
        what = f"the host name {host} does not resolve."
    else:
        what = f"{host} could not be reached."
    return (f"Couldn't reach your model endpoint: {what} Check the Base "
            f"URL in Settings.")


_HTTP = re.compile(r"LLM HTTP (\d{3})")


def _http(status: int) -> tuple[str, str | None]:
    if status in (401, 403):
        return (f"Your model endpoint rejected the API key (HTTP "
                f"{status}). Check the API key in Settings."), "settings"
    if status == 404:
        return ("Your model endpoint answered 404: the path or the model "
                "name is wrong. Check the Base URL and Model in Settings."), "settings"
    if status == 429:
        return ("Your model endpoint is rate-limiting requests (HTTP 429)."
                " Wait a moment and send it again."), None
    if status >= 500:
        return (f"Your model endpoint had an internal error (HTTP "
                f"{status}). Try again; if it keeps happening, check the "
                f"model server."), None
    return (f"Your model endpoint refused the request (HTTP {status}). "
            "Check the Model and Context window in Settings."), "settings"


def explain(exc: BaseException, base_url: str = "") -> str:
    """One sentence a person can act on, plus a short technical tail."""
    return explain_with_action(exc, base_url)[0]


def explain_with_action(exc: BaseException, base_url: str = "") -> tuple[str, str | None]:
    """Choose the text and its action together, never by matching the resulting text."""
    raw = str(exc)
    if isinstance(exc, LLMError):
        if raw.startswith("network error"):
            lead, action = _network(raw, base_url), "settings"
        elif match := _HTTP.search(raw):
            lead, action = _http(int(match.group(1)))
        else:
            lead, action = "Your model endpoint answered something unexpected.", None
        return f"{lead} ({_tail(raw)})", action
    return f"That turn failed: {type(exc).__name__}: {_tail(raw)}", None


#: Leads :func:`explain` writes when the model endpoint itself is at
#: fault: nothing answered at all, or a 5xx / 429 from upstream.
_ENDPOINT_DOWN_LEADS = (
    "Couldn't reach your model endpoint",
    "Your model endpoint had an internal error (HTTP 5",
    "Your model endpoint is rate-limiting requests (HTTP 429)",
)


def is_endpoint_down(text: str) -> bool:
    """True when explain() output says the endpoint, not the task, failed.

    A turn that dies this way is a transient upstream failure: the
    scheduler must back off, not count it toward disabling the task
    (gh #90). A 401/403/404 or any other refusal stays a task failure:
    the request itself is wrong, and retrying will not fix it.
    """
    return any(str(text or "").startswith(lead)
               for lead in _ENDPOINT_DOWN_LEADS)
