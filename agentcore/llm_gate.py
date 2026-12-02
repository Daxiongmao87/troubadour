"""Who gets the model first, and how many requests it takes at once.

One model endpoint serves a person's chat, their projects' workers, scheduled
tasks and check-ins. On a local server with a few slots they compete, and the
person typing should not wait behind a worker's long call. This gate sits in
:func:`agentcore.client.chat` (every request passes it) and decides, per
endpoint address:

* **User first (pause).** While a *user turn* is active on an endpoint,
  background requests to the same endpoint wait at the next call boundary: a
  call already running is never cut off, it simply is not followed by another
  until the person's turn is over (plus a short grace so two quick turns do
  not let a worker in between). A turn waiting on the person's approval does
  not hold anyone back. An endpoint nobody is chatting on is never paused, and
  a different endpoint is never affected: nothing competes there.
* **A limit on simultaneous requests**, per endpoint (0 = none). Waiting
  requests are served user-first, then in arrival order.

A waiter says why once (``_wait_note``), shows up in :func:`snapshot` (the
Projects tab reads it) and honours Stop (``_stop``). Everything is keyed by the
endpoint's base URL, across accounts, because contention is a property of the
server, not of an account; each request is judged against its *own*
account's settings.
"""
from __future__ import annotations

import contextlib
import itertools
import threading
import time

#: Seconds background stays paused after the last user turn on an endpoint ends.
GRACE_S = 2.0
_POLL_S = 0.25

_cv = threading.Condition()
_tickets = itertools.count()
_waiters: dict[int, dict] = {}          # ticket -> who is waiting, and why
_inflight: dict[str, int] = {}
_turns: dict[object, str] = {}          # token -> endpoint (active user turns)
_held: set = set()                      # tokens waiting on a person
_until: dict[str, float] = {}           # endpoint -> pause grace end


class Stopped(Exception):
    """Stop fired while a request was waiting for the model."""


def key(url) -> str:
    return str(url or "").rstrip("/")


def turn_begin(token, url) -> None:
    """A user turn starts on this endpoint: background yields to it."""
    with _cv:
        _turns[token] = key(url)
        _held.discard(token)
        _cv.notify_all()


def turn_end(token) -> None:
    with _cv:
        k = _turns.pop(token, None)
        _held.discard(token)
        if k is not None:
            _until[k] = time.monotonic() + GRACE_S
        _cv.notify_all()


def turn_hold(token) -> None:
    """The turn is waiting on a person (an approval): it holds no one back."""
    with _cv:
        if token in _turns:
            _held.add(token)
            _cv.notify_all()


def turn_resume(token) -> None:
    with _cv:
        _held.discard(token)
        if token in _turns:
            _cv.notify_all()


def _user_active(k: str) -> bool:
    if any(u == k and t not in _held for t, u in _turns.items()):
        return True
    return time.monotonic() < _until.get(k, 0.0)


def snapshot() -> dict:
    """Who is waiting and how many requests are in flight, per endpoint."""
    with _cv:
        return {"inflight": {k: v for k, v in _inflight.items() if v},
                "waiting": [dict(w) for w in _waiters.values()]}


def _first_ready(k: str, mine: tuple) -> bool:
    """True when no waiter on this endpoint that could go right now (not held
    back by the pause) outranks ``mine`` = (priority, ticket)."""
    for t, w in _waiters.items():
        if w["endpoint"] == k and not w["blocked"] and (w["prio"], t) < mine:
            return False
    return True


def _wait_for_turn(c: dict, k: str, user: bool, limit: int, pause: bool):
    """Block until this request may go; returns its ticket (or None if it
    never had to wait). Raises Stopped if Stop fires first."""
    stop = c.get("_stop")
    prio = 0 if user else 1
    ticket = None
    try:
        while True:
            blocked = (not user) and pause and _user_active(k)
            full = limit > 0 and _inflight.get(k, 0) >= limit
            mine = (prio, ticket if ticket is not None else float("inf"))
            if not blocked and not full and (limit <= 0 or _first_ready(k, mine)):
                return ticket
            if stop is not None and stop.is_set():
                raise Stopped()
            if ticket is None:
                ticket = next(_tickets)
                _waiters[ticket] = {"chat_id": c.get("_chat_id"), "endpoint": k,
                                    "since": time.time(), "prio": prio}
                note = c.get("_wait_note")
                if callable(note):
                    note("paused while you're chatting" if blocked
                         else "waiting for the model (it is busy with another request)")
            _waiters[ticket]["why"] = "pause" if blocked else "queue"
            _waiters[ticket]["blocked"] = blocked
            _cv.wait(_POLL_S)
    except BaseException:
        if ticket is not None:
            _waiters.pop(ticket, None)
            _cv.notify_all()
        raise


@contextlib.contextmanager
def slot(c: dict):
    """Hold one request slot on ``c``'s endpoint for the duration of a call."""
    k = key(c.get("base_url"))
    user = c.get("_priority") == "user"
    limit = int((c.get("_llm_limits") or {}).get(k, 0) or 0)
    pause = c.get("user_first", "pause") != "off"
    with _cv:
        ticket = _wait_for_turn(c, k, user, limit, pause)
        if ticket is not None:
            _waiters.pop(ticket, None)
        _inflight[k] = _inflight.get(k, 0) + 1
        _cv.notify_all()
    try:
        yield
    finally:
        with _cv:
            _inflight[k] = max(0, _inflight.get(k, 0) - 1)
            _cv.notify_all()
