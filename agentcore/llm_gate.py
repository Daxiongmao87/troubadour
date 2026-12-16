"""Who gets the model first, and how many requests it takes at once.

One model endpoint serves a person's chat, their projects' workers, scheduled
tasks and check-ins. On a local server with a few slots they compete, and the
person typing should not wait behind a worker's long call. This gate sits in
:func:`agentcore.client.chat` (every request passes it) and decides, per
endpoint address:

* **User first (pause).** While a *user turn* is active on an endpoint,
  background requests to the same endpoint wait at the next call boundary
  -- but only when the endpoint has no free slot for the user (gh #80):
  while it is under its limit, background requests may go, and a user
  request that finds it full preempts instead (see below). With no limit
  (0) there is no free slot to measure, so the historic pause stands: any
  background request waits for the turn to end. A call already running is
  never cut off, it simply is not followed by another until the person's
  turn is over (plus a short grace so two quick turns do not let a worker
  in between). A turn waiting on the person's approval does not hold
  anyone back. An endpoint nobody is chatting on is never paused, and
  a different endpoint is never affected: nothing competes there.
* **A limit on simultaneous requests**, per endpoint (0 = none). Waiting
  requests are served user-first, then in arrival order.
* **Preemption (gh #99).** A user request that finds the endpoint full does
  not wait behind background inference: it cancels just enough in-flight
  background calls to free a slot (newest first, so the least work is
  lost), waits for the slot to actually release, and only then proceeds.
  A cancelled call raises :class:`Preempted` in its own thread -- not a
  Stop, not a failure -- so its job requeues at its last safe checkpoint.
  The cancelled call keeps its ticket for the job that requeues it, so the
  re-run goes before jobs that queued behind it. If the cancel does not
  release the slot within :data:`PREEMPT_WAIT_S`, the endpoint is marked
  non-preemptible: the limitation is exposed in :func:`snapshot`, and while
  user-first is on no new background work is admitted to that endpoint's
  only slot (a provider that cannot release must not be handed the one
  interactive slot). A later cancel that does release clears the mark.

A waiter says why once (``_wait_note``), shows up in :func:`snapshot` (the
Projects tab reads it) and honours Stop (``_stop``). Everything is keyed by the
endpoint's base URL, across accounts, because contention is a property of the
server, not of an account; each request is judged against its *own*
account's settings.
"""
from __future__ import annotations

import contextlib
import logging
import threading
import time

log = logging.getLogger("troubadour.llm_gate")

#: Seconds background stays paused after the last user turn on an endpoint ends.
GRACE_S = 2.0
_POLL_S = 0.25
#: How long a user request waits for a cancelled background call to release
#: its slot before concluding the provider cannot preempt (gh #99).
PREEMPT_WAIT_S = 5.0
#: How long a cancelled call's place in the queue is held for the job that
#: requeues it (gh #99). A requeue comes back through a supervisor tick
#: (every PROJECT_TICK_S, 15 s) or a prompt retry, so the hold outlasts
#: both; a job that never returns stops holding the queue after this.
RESERVATION_HOLD_S = 30.0

_cv = threading.Condition()
#: Next call id (also the waiter ticket). Allocated under ``_cv`` so a
#: preemption can record the ceiling: which calls arrived before it.
_seq = 0
_waiters: dict[int, dict] = {}          # ticket -> who is waiting, and why
_inflight: dict[str, int] = {}
_turns: dict[object, str] = {}          # token -> endpoint (active user turns)
_held: set = set()                      # tokens waiting on a person
_until: dict[str, float] = {}           # endpoint -> pause grace end
#: call_id -> in-flight call record (endpoint, chat, priority, cancel handle)
_calls: dict[int, dict] = {}
#: Endpoints that proved they cannot release a slot on cancel (gh #99).
_non_preemptible: set[str] = set()
#: (endpoint, chat_id) -> (ticket, expires_at, ceiling) of a call cancelled
#: for a user request, so the job that requeues it re-enters ahead of jobs
#: that queued behind it -- and later jobs cannot take its place while it
#: is on its way back (a failed attempt keeps the place for the retry).
#: ``ceiling`` is the next call id at cancel time: only jobs that arrived
#: before the cancel are held, so a job that never returns cannot block
#: jobs that arrive after it.
_reservations: dict[tuple, tuple] = {}
#: Endpoint cooling-off query, supplied by agentcore.client at import.
#: Overflow selection treats a cooling endpoint as unavailable instead of
#: claiming a slot and failing at transport time.
_cooling_check = None


def set_cooling_check(fn) -> None:
    """Install the client's endpoint_cooling(url) query for the gate."""
    global _cooling_check
    _cooling_check = fn


def _cooling(url) -> bool:
    fn = _cooling_check
    if fn is None:
        return False
    try:
        return bool(fn(key(url)))
    except Exception:  # noqa: BLE001 - a broken query must not stop the gate
        return False


class Stopped(Exception):
    """Stop fired while a request was waiting for the model."""


class Preempted(Exception):
    """A background call was cancelled so a live user request could use the slot.

    Not a Stop and not a failure: the caller requeues the job at its last
    safe checkpoint (completed work stays stored, partial output is
    dropped). Never raised for a call the person is waiting on.
    """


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
    """Who is waiting and how many requests are in flight, per endpoint.

    ``non_preemptible`` names endpoints that proved they cannot release a
    slot on cancel (gh #99): background work is not admitted to their only
    slot while user-first is on.
    """
    with _cv:
        return {"inflight": {k: v for k, v in _inflight.items() if v},
                "waiting": [dict(w) for w in _waiters.values()],
                "non_preemptible": sorted(_non_preemptible)}


def reset_non_preemptible(endpoint=None) -> None:
    """Forget the non-preemptible mark (tests, or an operator who fixed the
    provider). A cancel that does release also clears it."""
    with _cv:
        if endpoint is None:
            _non_preemptible.clear()
        else:
            _non_preemptible.discard(key(endpoint))


def _reservation_holds(k: str, call_id: int, limit: int) -> bool:
    """True when a cancelled call's place is being held for its job on ``k``
    and this caller arrived after it but before the cancel -- and taking a
    slot now would leave none for the job on its way back. The holder
    itself (it re-enters with the reserved ticket), jobs that were already
    ahead of it, and jobs that arrived after the cancel are not held, and
    with spare slots nobody waits. Expired holds are dropped.
    Caller holds ``_cv``."""
    if limit <= 0:
        return False
    now = time.monotonic()
    ahead = 0
    for (ek, _), (ticket, exp, ceiling) in list(_reservations.items()):
        if ek != k:
            continue
        if exp <= now:
            _reservations.pop((ek, _), None)
            continue
        if ticket < call_id < ceiling:
            ahead += 1
    return bool(ahead) and _inflight.get(k, 0) + ahead >= limit


def register_cancel(call_id: int, fn) -> None:
    """The in-flight call ``call_id`` can be ended by calling ``fn``.

    The handle is set once the call's transport exists (the client sets it
    when its HTTP response arrives) and cleared when the call ends. The
    callback must be non-blocking: it runs off the gate's lock, from a
    short-lived thread the gate spawns when a user request preempts, so it
    ends the call's transport and returns -- it must not wait on the gate
    or on any lock the reader thread holds.
    """
    with _cv:
        entry = _calls.get(call_id)
        if entry is not None:
            entry["cancel"] = fn


def clear_cancel(call_id: int) -> None:
    with _cv:
        entry = _calls.get(call_id)
        if entry is not None:
            entry["cancel"] = None


def note_cancel_degraded(call_id: int) -> None:
    """The cancel for ``call_id`` could not reach the provider's socket
    (gh #119 r1): it fell back to a plain close, which does not unblock a
    thread parked in a socket read. A slot still held after such a cancel
    proves nothing about the endpoint, so the wait gives up on this
    preemption without marking the endpoint non-preemptible.
    """
    if call_id is None:
        return
    with _cv:
        entry = _calls.get(call_id)
        if entry is not None:
            entry["cancel_degraded"] = True


def _first_ready(k: str, mine: tuple) -> bool:
    """True when no waiter on this endpoint that could go right now (not held
    back by the pause) outranks ``mine`` = (priority, ticket).

    An overflow waiter waits on both its primary and alternate endpoints, so
    it is visible to fairness checks on either one.
    """
    for t, w in _waiters.items():
        endpoints = w.get("endpoints") or {w["endpoint"]: w["limit"]}
        if k not in endpoints or (w["prio"], t) >= mine:
            continue
        if k == w["endpoint"]:
            # The waiter's own endpoint keeps its full blocked state
            # (pause, non-preemptible, reservation hold).
            if w.get("blocked"):
                continue
        else:
            cap = endpoints[k]
            blocked = (w["prio"] != 0 and w.get("pause", True)
                       and cap <= 0 and _user_active(k))
            if blocked:
                continue
        cap = endpoints[k]
        # Accounts can share a URL but have different limits. Recompute
        # capacity now, before the earlier waiter has necessarily woken up.
        if cap > 0 and _inflight.get(k, 0) >= cap:
            continue
        return False
    return True


def _run_cancels(k: str, fns) -> None:
    """Invoke cancel handles off the gate's lock (gh #119 r1): a handle
    that re-entered the gate or took a lock the reader thread holds would
    deadlock every waiter on every endpoint if it ran under ``_cv``.
    Runs on a short-lived daemon thread the gate spawns per preemption.
    """
    for fn in fns:
        try:
            fn()
        except Exception:  # noqa: BLE001 - a failed cancel is a failed preemption, seen by the wait
            log.warning("cancel of a background call on %s failed", k)


def _preempt_for_user(k: str, need: int):
    """Cancel background calls on ``k`` so a user request can proceed.

    Newest first: the least work is lost. A cancelled call keeps its
    ticket for the job that requeues it, so the re-run goes before jobs
    that queued behind it. Returns ``(how many were cancelled, their call
    ids)``: the waiter watches only its own cancellations (gh #119 r1) --
    another waiter's slow release must not mark the endpoint
    non-preemptible. The caller holds ``_cv``; the cancel handles run
    off the lock (see :func:`_run_cancels`).
    """
    cands = [e for e in _calls.values()
             if e["endpoint"] == k and not e["user"]
             and e.get("cancel") is not None and not e.get("cancelled")]
    cands.sort(key=lambda e: e["started"], reverse=True)
    ids = set()
    fns = []
    for e in cands[:need]:
        e["cancelled"] = True
        ids.add(e["call_id"])
        if e.get("chat_id") is not None:
            _reservations[(k, e["chat_id"])] = (
                e["call_id"], time.monotonic() + RESERVATION_HOLD_S, _seq)
        fns.append(e["cancel"])
    if ids:
        _cv.notify_all()
        threading.Thread(target=_run_cancels, args=(k, fns),
                         daemon=True).start()
    return len(ids), frozenset(ids)


def _preempt_outcome(k: str, preempt_state):
    """What a waiter's own cancellations came to (gh #99, #119 r1).

    ``preempt_state`` is ``(t0, call_ids)`` of the calls this waiter
    cancelled. Caller holds ``_cv``. Returns:

    * ``"waiting"`` -- still inside PREEMPT_WAIT_S, keep waiting.
    * ``"released"`` -- every call this waiter cancelled is gone: the
      slot freed (something else still holds it -- try again, it may be
      cancellable too).
    * ``"degraded"`` -- the calls still holding the slot were cancelled
      on the degraded path (no socket reached): the provider may be
      perfectly preemptible, we just could not end its connection, so
      this proves nothing -- stop trying, but do not mark the endpoint.
    * ``"stuck"`` -- a call this waiter really cancelled is still holding
      the slot past the wait: the provider does not release on cancel.

    Invariant: only the waiter's own ids are ever consulted. A different
    waiter's cancelled call, slow to release, is that waiter's business.
    """
    t0, ids = preempt_state
    if time.monotonic() - t0 <= PREEMPT_WAIT_S:
        return "waiting"
    held = [e for e in _calls.values()
            if e["endpoint"] == k and e["call_id"] in ids
            and e.get("cancelled")]
    if not held:
        return "released"
    if all(e.get("cancel_degraded") for e in held):
        return "degraded"
    return "stuck"


def _wait_for_turn(c: dict, k: str, user: bool, limit: int, pause: bool,
                   call_id: int):
    """Block until this request may go; returns its ticket. Raises Stopped
    if Stop fires first."""
    stop = c.get("_stop")
    prio = 0 if user else 1
    ticket = None
    # gh #99 preemption state for this waiter: None = no cancel
    # outstanding, (t0, call_ids) = calls this waiter cancelled,
    # awaiting the release, "done" = this waiter proved the endpoint
    # non-preemptible (or gave up on a degraded cancel), so no further
    # attempt can help. Only this waiter's own ids are ever consulted:
    # another waiter's slow release is that waiter's business.
    preempt_state = None
    try:
        while True:
            full = limit > 0 and _inflight.get(k, 0) >= limit
            alternate = c.get("_overflow") if not user else None
            target = key(alternate["base_url"]) if alternate else None
            primary_cooling = bool(alternate) and _cooling(k)
            target_cooling = bool(alternate and target and target != k
                                  and _cooling(target))
            # A cooling endpoint is unavailable for overflow selection. If
            # the other endpoint is also cooling there is nowhere to route,
            # so let the transport report the cooling error instead of
            # parking the job until one cool-down expires.
            cooling_blocks = primary_cooling and not target_cooling
            # A full endpoint queues workers in ticket order. Marking them
            # paused lets a later worker win the lock and skip their tickets
            # as soon as a slot frees. Only unlimited endpoints pause (#143).
            blocked = (not user) and pause and limit <= 0 and _user_active(k)
            # gh #99: an endpoint that proved it cannot release a slot
            # on cancel takes no new background work on its only slot
            # while user-first is on -- the person could arrive
            # mid-generation and wait behind work nothing can move.
            nonpre = ((not user) and pause and limit == 1
                      and k in _non_preemptible)
            # gh #99: a cancelled call's place is held for its job
            # while it requeues -- a later job must not take the slot
            # the re-run is owed, not even across a failed attempt and
            # its backoff. The holder itself is not held back.
            held = (not user) and _reservation_holds(k, call_id, limit)
            mine = (prio, call_id)
            ready = not (blocked or nonpre or full or held or cooling_blocks) and (
                limit <= 0 or _first_ready(k, mine))
            # Select and claim under the same condition lock. While both are
            # busy, either endpoint releasing a slot wakes this ticket.
            if alternate and (not ready or (pause and _user_active(k))):
                cap = (c.get("_llm_limits") or {}).get(target, 0)
                if (target != k and not target_cooling
                        and (not cap or _inflight.get(target, 0) < cap)
                        and not (pause and not cap and _user_active(target))
                        and not (pause and cap == 1 and target in _non_preemptible)
                        and not _reservation_holds(target, call_id, cap)
                        and _first_ready(target, mine)):
                    c.update(alternate)
                    return call_id
            if ready:
                if isinstance(preempt_state, tuple):
                    # The cancel did release the slot: this endpoint can
                    # preempt after all.
                    _non_preemptible.discard(k)
                return call_id
            if stop is not None and stop.is_set():
                raise Stopped()
            if user and full and preempt_state is None:
                # A call that just took the slot has no cancel handle
                # until its transport exists, so an attempt that finds
                # nothing cancellable is retried on the next poll; only
                # a proved failure stops the attempts.
                need = _inflight.get(k, 0) - limit + 1
                n, ids = _preempt_for_user(k, need) if need > 0 \
                    else (0, frozenset())
                if n:
                    preempt_state = (time.monotonic(), ids)
            if isinstance(preempt_state, tuple):
                outcome = _preempt_outcome(k, preempt_state)
                if outcome == "stuck":
                    # A call this waiter really cancelled is still
                    # holding the slot: this provider does not release
                    # on cancel. Say so, and stop trying -- the user
                    # waits for the generation instead.
                    _non_preemptible.add(k)
                    log.warning("endpoint %s did not release a cancelled "
                                "slot; marking non-preemptible", k)
                    preempt_state = "done"
                elif outcome == "degraded":
                    # The cancel never reached the provider's socket, so
                    # the still-held slot proves nothing about the
                    # endpoint: stop trying, but do not mark it.
                    log.info("endpoint %s: cancel could not reach the "
                             "socket; not marking non-preemptible", k)
                    preempt_state = "done"
                elif outcome == "released":
                    # This waiter's cancelled calls did release;
                    # something else still holds the slot -- try again,
                    # it may be cancellable too.
                    preempt_state = None
            if ticket is None:
                ticket = call_id
                endpoints = {k: limit}
                if alternate and target != k:
                    endpoints[target] = ((c.get("_llm_limits") or {}).get(target, 0))
                _waiters[ticket] = {"chat_id": c.get("_chat_id"), "endpoint": k,
                                    "endpoints": endpoints, "pause": pause,
                                    "since": time.time(), "prio": prio, "limit": limit}
                note = c.get("_wait_note")
                if callable(note):
                    if nonpre:
                        note("waiting for the model (it can't release its "
                             "slot, so background work is paused while "
                             "your chat comes first)")
                    # gh #80: the pause note is only for a request held
                    # back by the pause itself (no limit to measure
                    # against). A request held back because the endpoint
                    # is full gets the queue note, even mid-turn.
                    elif blocked:
                        note("paused while you're chatting")
                    else:
                        note("waiting for the model (it is busy with another request)")
            _waiters[ticket]["why"] = ("non-preemptible" if nonpre else
                                       "pause" if blocked
                                       else "queue")
            _waiters[ticket]["blocked"] = blocked or nonpre or held
            _cv.wait(_POLL_S)
    except BaseException:
        if ticket is not None:
            _waiters.pop(ticket, None)
            _cv.notify_all()
        raise


@contextlib.contextmanager
def slot(c: dict):
    """Hold one request slot on ``c``'s endpoint for the duration of a call.

    Yields the call id: the client registers a cancel handle against it
    (see :func:`register_cancel`) so a user request can preempt this call.
    """
    k = key(c.get("base_url"))
    user = c.get("_priority") == "user"
    limit = int((c.get("_llm_limits") or {}).get(k, 0) or 0)
    pause = c.get("user_first", "pause") != "off"
    global _seq
    used_reservation = None
    with _cv:
        call_id = _seq
        _seq += 1
        if not user:
            # gh #99: a preempted job re-enters ahead of jobs that queued
            # behind it -- it keeps the cancelled call's ticket. An
            # overflow request may have been preempted on either endpoint
            # it can use, so look for a reservation on both.
            candidates = [k]
            other = c.get("_overflow") or {}
            other_k = key(other.get("base_url"))
            if other_k and other_k != k:
                candidates.append(other_k)
            for candidate in candidates:
                rkey = (candidate, c.get("_chat_id"))
                reserved = _reservations.pop(rkey, None)
                if reserved is not None:
                    call_id = reserved[0]
                    used_reservation = (rkey, reserved)
                    break
        ticket = _wait_for_turn(c, k, user, limit, pause, call_id)
        k = key(c.get("base_url"))
        if ticket is not None:
            _waiters.pop(ticket, None)
        _inflight[k] = _inflight.get(k, 0) + 1
        _calls[call_id] = {"call_id": call_id, "endpoint": k,
                           "chat_id": c.get("_chat_id"), "user": user,
                           "cancel": None, "started": time.monotonic(),
                           "cancelled": False, "cancel_degraded": False}
        _cv.notify_all()
    try:
        yield call_id
    except BaseException:
        # gh #99: the call did not complete, so its place in the queue
        # is kept for the retry -- a 429 and its backoff must not let a
        # later job take the slot the re-run is owed. (A call that was
        # itself preempted already has its place re-held by the cancel.)
        if used_reservation is not None:
            rkey, (ticket, _exp, ceiling) = used_reservation
            with _cv:
                _reservations[rkey] = (
                    ticket, time.monotonic() + RESERVATION_HOLD_S, ceiling)
        raise
    finally:
        with _cv:
            _calls.pop(call_id, None)
            _inflight[k] = max(0, _inflight.get(k, 0) - 1)
            _cv.notify_all()
