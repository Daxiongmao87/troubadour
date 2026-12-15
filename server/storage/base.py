"""Shared pieces of the storage layer: errors, validators, constants.

Everything a :class:`server.db.Store` mixin (server/storage/*.py) and
server/db.py itself need in common: the ``StoreError`` contract, the text
validators and their ceilings, password hashing, the ``_rolls_back``
write-transaction guard, the Feed's schema and column list, and the
memory-file names and templates. Mixins import from here, never from
server/db.py, so there is no import cycle.
"""
import functools
import hashlib
import hmac
import logging
import secrets
import sqlite3
import time

log = logging.getLogger("troubadour.storage.base")


def _valid_email(email):
    """A single @ and an interior dot in the domain, in linear time."""
    local, _, domain = email.partition("@")
    return bool(local and "@" not in domain and "." in domain[1:-1]
                and not any(c.isspace() for c in email))


# gh #68: files the user owns. AGENTS.md is how work gets done
# here, TOOLS.md this machine's quirks, USER.md who the user is.
# gh #67: two of them carry consent -- PROACTIVE_PREFERENCES.md says
# what may be spoken of, HEARTBEAT.md what the heartbeat re-asks.
MEMORY_NAMES = ("MEMORY", "SOUL", "IDENTITY", "AGENTS", "TOOLS", "USER",
                "PROACTIVE_PREFERENCES", "HEARTBEAT")
_MEMORY_TEMPLATE = "# {name}\n"
# gh #67: the consent files ship written out -- a bare heading is not
# a document a user can react to. The parenthetical lines guide
# without scheduling or denying anything (both parsers skip them).
_CONSENT_TEMPLATES = {
    "PROACTIVE_PREFERENCES": (
        "# PROACTIVE_PREFERENCES\n\n"
        "## Tell me about\n"
        "(topics you want brought to you; the Feed and check-ins "
        "follow this)\n\n"
        "## Never tell me about\n"
        "(one topic per line; these are refused before anything is "
        "written)\n\n"
        "## When\n"
        "(quiet hours live in Settings; the agent speaks inside them "
        "only)\n\n"
        "## How\n"
        "(how direct, how often, what tone)\n"
    ),
    "HEARTBEAT": (
        "# HEARTBEAT\n\n"
        "Checks for changes that need your attention. An "
        "empty list means the heartbeat stays silent.\n\n"
        "## Checks\n"
        "(one question per line, e.g. Did the scheduled deploy start failing?)\n"
    ),
}
# gh #63: the anchored main thread's label of record. Every write site
# and the sidebar read this one constant; a title nobody chose
# no longer ships from a literal.
ANCHOR_TITLE = "Main Chat"
# gh #64: the whole taxonomy. ``assistant`` is the anchor, ``side`` the
# user's own threads, ``agent`` a machine transcript. ``main`` was never
# a category -- it is what a row was stamped with before #48 anchored
# the main thread -- so it is migrated away at boot and never written.
CHAT_KINDS = ("assistant", "side", "agent")
# gh #65: the event types that END a turn. A chat whose newest row is
# anything else belongs to a turn whose process died before it could
# write the closing line -- see Store._heal_interrupted_turns.
# ``interrupted`` is written only by that heal, never by a live turn.
TERMINAL_EVENT_TYPES = ("assistant_message", "error", "interrupted")
# gh #22: stored rows that are written into a chat from outside any turn.
# A notice (Supervisor.notify_human) lands in the manager or main chat
# whenever background work has something to say, usually after that chat's
# last turn closed. It neither opens nor closes a turn, so the boot heal
# looks past it to the newest row that belongs to a turn.
OUT_OF_TURN_EVENT_TYPES = ("notice",)


class StoreError(RuntimeError):
    """Raised for store-level failures (auth, not-found, persistence)."""


class WriteFencedError(RuntimeError):
    """A write refused because an update's write fence is active (#97).

    The write was refused, never applied: nothing was written and then
    reverted, and nothing was spooled for later. ``retry_after_s`` is
    how long the caller should wait before retrying (seconds until the
    fence's bound); the HTTP edge maps this to 503 + Retry-After.

    Deliberately NOT a StoreError: route handlers catch StoreError and
    answer 400, which would swallow a fence refusal into a validation
    error. A refused write is not a bad request -- the request is fine,
    the server is briefly not accepting writes -- so it must reach the
    app-level handler that answers 503.
    """

    def __init__(self, message: str, *, retry_after_s: int = 60):
        super().__init__(message)
        self.retry_after_s = max(1, int(retry_after_s))


#: How stale ``users.last_seen`` may get before a request refreshes it.
_SEEN_EVERY_S = 3600

#: Ceilings for user-authored text (audit R-3). An unbounded title or
#: prompt reaches every list render and, for the Feed prompt, the model
#: request, so the store refuses what no screen could show anyway.
MAX_TITLE = 200
MAX_TEXT = 8000
MAX_PROMPT = 4000
MAX_SETTING = 2000


#: Settings columns that hold free text (never numbers or objects).
_TEXT_SETTINGS = ("base_url", "api_key", "model", "subagent_base_url",
                  "subagent_api_key", "subagent_model")


def _text(value, label, limit, required=False):
    """Validate one user-authored string and return it unchanged.

    Raises StoreError (a 400 at the HTTP edge) when ``value`` is not
    text, is empty while ``required``, or exceeds ``limit``. Never
    coerces: a number passed as a title is a client bug to report, not
    a value to store as "5".
    """
    if not isinstance(value, str):
        raise StoreError(f"{label} must be text")
    if required and not value.strip():
        raise StoreError(f"{label} required")
    if len(value) > limit:
        raise StoreError(f"{label} must be at most {limit} characters")
    return value


def _hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=1 << 14, r=8,
                        p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def _verify_password(password, stored):
    try:
        scheme, salt_hex, dk_hex = stored.split("$", 2)
        dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex),
                            n=1 << 14, r=8, p=1,
                            dklen=len(bytes.fromhex(dk_hex)))
        return scheme == "scrypt" and hmac.compare_digest(dk.hex(), dk_hex)
    except (ValueError, TypeError, AttributeError):
        return False


def _valid_hhmm(v):
    import re as _re
    return bool(_re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", v))


def _rollback_thread_conn(obj) -> None:
    """Roll this thread's connection back, never masking the original error."""
    conn = getattr(getattr(obj, "_local", None), "conn", None)
    if conn is not None:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass  # never mask the original failure


def _refuse_if_fenced(fence_mod, conn=None, *, count: bool = True) -> None:
    """Raise WriteFencedError when the update fence is active (#97).

    ``conn`` is rolled back first when given: the caller has already
    opened a write transaction on it, and a refused write must leave
    nothing behind to be reverted later. ``count`` is False for
    engine-level admission checks (#110 review, round 8): those refuse
    before any Store write is attempted, so counting them would
    inflate ``writes_refused`` -- only refusals that reach this
    enforcement seam count (the decorator calls with the default).
    The client-facing message names the pause and the retry window
    only: the updater job id is internal orchestration state, so it
    stays server-side (this log line), never in a 503 body or a
    ``write_fenced`` frame (#110 review, round 8).
    """
    fence = fence_mod.write_fence_active()
    if fence is None:
        return
    if conn is not None:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
    if count:
        fence_mod.note_refused_write()
    log.info("write refused by the update fence (job %s)",
             fence.get("job_id"))
    retry = int(float(fence.get("fence_until") or 0) - time.time())
    raise WriteFencedError(
        "Writes are paused while the server updates; this write was "
        "refused, not applied -- retry after the update completes.",
        retry_after_s=retry if retry > 0 else 60,
    )


#: How long a fenced write transaction's BEGIN IMMEDIATE waits for the
#: SQLite write lock (#110 review, round 8): the connection's own busy
#: timeout is 30 s (see Store._conn), so a read-like decorated call
#: that only early-returns used to die 'database is locked' when an
#: external writer (a migration script, a backup tool, an admin CLI)
#: held the lock past it -- a regression outside the update window,
#: since those calls never took the write lock before. The BEGIN below
#: runs with this raised bound and restores the connection's own
#: timeout afterwards: the call waits out a slow holder instead of
#: failing, and still fails (rather than hanging forever) when the
#: holder never releases. 120 s is a judgment bound -- long enough to
#: ride out the drain (60 s bounded) and a migration, short enough
#: that a stuck lock still surfaces. It does not change the fence
#: itself: while fenced, writes are refused at the pre-check and never
#: reach this BEGIN.
_FENCED_BEGIN_BUSY_TIMEOUT_MS = 120_000


def _fenced_call(obj, fn, a, k):
    """Run ``fn`` as one fenced write transaction (#97, review of #110).

    The fence check alone cannot close the admission race: a write
    that passes it just before the updater sets the fence can still
    be waiting for ``self._lock`` -- or doing pre-SQL work -- when the
    updater's drain acquires and releases ``BEGIN IMMEDIATE`` and the
    snapshot is taken, and then commit after the snapshot. A rollback
    would revert that acknowledged write, defeating the fence.

    So admission and draining share one synchronization, the SQLite
    write lock itself (the drain runs in a separate process, so no
    in-process lock can reach it):

    * under ``self._lock`` (taken by the decorator, so no thread can
      be holding the write lock while waiting for the store lock --
      the lock order is always store lock, then SQLite write lock),
      open the write transaction with ``BEGIN IMMEDIATE`` -- this
      acquires the RESERVED lock the drain's ``BEGIN IMMEDIATE`` also
      needs, so the drain cannot succeed while this write is open;
    * re-check the fence once that transaction is held. A fence set
      after the first check but before the ``BEGIN`` is now visible
      and the write refuses; a fence set after the ``BEGIN`` leaves
      the drain waiting on this transaction until it commits, so the
      snapshot includes the write.

    Either the write commits before the snapshot, or it refuses --
    never commits after it. A nested decorated call (``chat_create``
    -> ``_insert_chat``) joins the outer transaction instead: the
    outer call already synchronized, so no second ``BEGIN`` is taken
    -- and, since round 5, no second fence check either (see below).
    But joining is not enough on its own (#110 review, round 8,
    Codex P1): a nested call that COMMITS -- ``chat_create`` via
    ``_insert_chat``'s default ``_commit=True`` -- ends the outer
    transaction and releases the write lock, so a fence set after
    that commit can snapshot before the outer method's later writes
    commit. A method that composes several writes must therefore pass
    ``_commit=False`` down (``project_add`` does, like
    ``create_user`` / ``create_user_with_invite`` since round 5), so
    the single commit at the end settles the whole composition
    inside this transaction.

    The ``BEGIN`` is deliberately NOT gated on the fence file's
    existence: a write that stats "no fence" just before the fence is
    set would hold no transaction for the drain to wait on, and could
    commit after the snapshot -- the exact race this closes. The cost
    is that every write holds the RESERVED lock for its whole body;
    that is accepted, because the store lock already serializes writes
    on one Store, and in WAL mode a writer does not block readers.

    The transaction this call opens is closed by the call itself: a
    method that returns without writing or committing (the
    ``internal_channel`` / ``feed_add`` early returns) would
    otherwise leave its connection holding the write lock
    indefinitely -- on the old code no transaction was ever opened
    on those paths, so nothing was held -- and every other
    connection's write would then die 'database is locked' (seen in
    test_feed_react: a leaked transaction stalled another process's
    writes for the full busy timeout). So when the method returns
    with the transaction still open and nothing written in it, roll
    it back: it loses nothing. A method that wrote without
    committing keeps the old behaviour (its rows stay in the open
    transaction for the caller to settle, as before). The
    ``total_changes`` comparison is valid only because ``self._lock``
    is held for the whole call: no other thread can commit on this
    connection between ``changes_before`` and the check.

    Two limits of that comparison, both audited (#110 review, round 3):

    * Lock-hold duration: every write holds the RESERVED lock for its
      whole body, including the 16 decorated methods that can return
      before their first write statement (guard clauses, and delegates
      to a nested decorated call). The guards are cheap -- a kind
      check, an empty-topic check, a duplicate check -- so no long
      Python-side work runs under the lock, and the rollback above
      releases it as soon as the method returns. Deferring the BEGIN
      to the first write would reopen the admission race for the
      general case, so the hold is accepted: the store lock already
      serializes writers on one Store, cross-process contention is
      limited to the updater's migration subprocess and the drain, and
      in WAL mode a writer does not block readers.
    * Net-zero DML: the review's premise does not hold -- ``total_changes``
      is cumulative rows-touched, not net: an INSERT followed by a DELETE
      of the same row adds 2, so the comparison sees the DML and leaves
      the transaction for the caller, exactly as for any other write.
      Verified directly against SQLite (INSERT +1, DELETE +1). The check
      rolls back only when no DML statement modified any row at all --
      including DML that matched zero rows, which loses nothing. The
      audit stands behind it either way: of the four decorated methods
      whose own body writes without committing, one commits through its
      delegate, one runs boot-exempt, and the remaining two do
      single-INSERT / UPDATE-only DML. Pinned by
      ``test_fenced_call_leave_open_shapes`` and, for real methods,
      ``test_fenced_call_real_method_shapes`` (#110 review, round 4).

    Cross-process contention, re-examined (#110 review, round 4, E3;
    mitigated round 8): the unconditional BEGIN means a decorated
    method that ends up only reading (a guard-clause early return)
    now takes the RESERVED lock and can die 'database is locked'
    where it previously succeeded as a read. In practice the window
    does not exist outside an update: the updater's migration
    subprocess holds the write lock only while the fence is active
    (step 7, after the fence is set at step 5), and while the fence
    is active every Store write is refused at the pre-check and never
    reaches this BEGIN -- and the drain, the only other cross-process
    writer, is 60 s bounded and also runs fenced. The residual case
    needs an external process holding the write lock past the busy
    timeout with no fence up at all (a long migration script, a
    backup tool, an admin CLI). Rather than deferring the BEGIN to
    the first write -- which would reopen the admission race -- the
    BEGIN runs with a raised busy timeout
    (:data:`_FENCED_BEGIN_BUSY_TIMEOUT_MS`), so the call waits out
    a slow holder instead of failing, and still fails when the
    holder never releases. Pinned by
    ``test_decorated_early_return_under_contention`` (waits out a
    short holder now) and ``test_begin_waits_past_raised_busy_bound``
    (#110 review, round 8: the raised bound is what governs).

    Worst-case latency for read-only decorated calls (#110 review,
    round 11, Medium): the mitigation above is a latency budget, not
    a free wait. A guard-clause early return (``internal_channel``
    when the channel exists, ``feed_add`` batch dedupe, and the other
    ~16 decorated methods that can return before their first write)
    still takes ``BEGIN IMMEDIATE`` first, so under external
    contention one such call can block for up to the raised busy
    timeout -- ``_FENCED_BEGIN_BUSY_TIMEOUT_MS`` (120 s) -- before
    its body even runs, where the same call used to fail fast at the
    connection's own 30 s timeout (or succeed as a lock-free read
    when no writer held the lock). A legitimately stuck external
    writer therefore delays each decorated call by up to ~120 s, and
    a burst of them can cascade into request timeouts; the 120 s
    bound is the design (long enough to ride out the drain and a
    migration, short enough that a stuck lock still surfaces), not a
    value to raise casually. The raise itself is per-call on this
    thread's connection, which is shared with subsequent non-fenced
    work, and it is restored in the ``finally`` below -- on every
    path out of the BEGIN block, including a ``BEGIN`` that raises a
    non-OperationalError, so no exception between the raise and the
    restore can leave the connection at 120 s for unrelated writes.
    Pinned by ``test_busy_timeout_restored_when_begin_raises``
    (round 11).

    Isolation level (#110 review, round 4): the connection keeps
    Python's default ``isolation_level=""`` (implicit transactions),
    and the explicit BEGIN above is still safe -- it runs before
    ``fn()`` does any DML, while no transaction is open. A SELECT
    never opens one, and DML sets ``in_transaction``, so the guard
    catches every already-open transaction (verified directly against
    SQLite: a second BEGIN raises "cannot start a transaction within a
    transaction", which is why the guard exists). The one decorated
    method whose body issues its own BEGIN, ``_migrate_feed_posts``,
    runs fence-exempt from ``_create_schema`` during ``Store.__init__``,
    so it never meets this BEGIN. Pinned by
    ``test_begin_immediate_isolation_level``.

    Already-open transactions (#110 review, round 4, High; round 5,
    Codex P2): when ``conn.in_transaction`` is already true -- a
    nested decorated call, or a transaction a decorated method left
    open for its caller -- this call joins it instead of taking its
    own BEGIN, and the post-transaction re-check is skipped with it.
    Since round 5 it also skips the pre-check: the outer call already
    passed it, and re-checking here would break the outer method's
    atomicity -- ``create_user`` commits the user and settings, then
    its nested ``_insert_chat`` would refuse on a fence set in
    between, and registration would 503 on an account that already
    exists (retry: "email already registered"; the invite use never
    consumed). That is closed by the drain, not by this function: an
    open write transaction holds the RESERVED lock (the only BEGINs
    in the codebase are BEGIN IMMEDIATE, and DML under the default
    isolation level opens one too), so the updater's drain cannot
    succeed while it is open -- the snapshot cannot be taken under
    it, and the write either commits before the snapshot or the drain
    times out and the update fails. Pinned by
    ``test_open_transaction_blocks_drain`` and, for the nested
    refusal, ``test_nested_call_does_not_recheck_fence``.
    """
    try:
        from server import write_fence as _fence
    except ImportError:
        _fence = None
    conn = None
    try:
        conn = obj._conn
    except Exception as exc:  # noqa: BLE001 - fail closed, never unfenced
        # #110 review, round 4 (storage/base.py, review-o-tron High):
        # a connection that cannot be acquired must not silently
        # disable enforcement -- the write below would run with no
        # BEGIN and no post-transaction re-check. When a fence is
        # active the write is refused with the actionable error (it
        # would have been refused anyway); otherwise the original
        # failure is raised, so the write fails loudly instead of
        # running unfenced. In practice fn() would raise the same
        # error on its first DB access, but a method that returns
        # before touching the DB, or swallows the error, must not slip
        # through.
        log.error("could not acquire the store connection for a fenced "
                  "write: %s", exc)
        if _fence is not None:
            _refuse_if_fenced(_fence)
        raise
    opened = False
    changes_before = None
    if conn is not None and conn.in_transaction:
        # #110 review, round 5 (Codex P2): joining an already-open
        # transaction -- a nested decorated call, or a transaction a
        # decorated method left open for its caller. No fence check
        # here: the outer call already passed it (or is fence-exempt),
        # and this transaction holds RESERVED, so the drain waits on
        # it. Re-checking would refuse a composed write whose first
        # half already committed.
        pass
    elif conn is not None:
        if _fence is not None:
            _refuse_if_fenced(_fence)
        # #110 review, round 8: raise the busy timeout for this BEGIN
        # (see _FENCED_BEGIN_BUSY_TIMEOUT_MS) and restore it after,
        # so a read-like decorated call waits out a slow external
        # holder instead of dying 'database is locked' at 30 s. The
        # raise is best-effort: if the PRAGMA itself fails, the BEGIN
        # below still runs with the connection's own timeout.
        _prev_busy = None
        try:
            try:
                _prev_busy = conn.execute(
                    "PRAGMA busy_timeout").fetchone()[0]
                conn.execute(
                    "PRAGMA busy_timeout = "
                    f"{_FENCED_BEGIN_BUSY_TIMEOUT_MS}")
            except sqlite3.Error:
                _prev_busy = None
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                msg = str(exc)
                if "cannot start a transaction within a transaction" in msg:
                    # Already in a transaction: a nested decorated call whose
                    # outer call already synchronized; join its transaction.
                    pass
                elif "database is locked" in msg:
                    # #110 review: another connection (e.g. the updater's
                    # migration subprocess) held the write lock past the busy
                    # timeout. If the fence is up, refuse cleanly (503 with
                    # retry guidance) instead of surfacing a 500; otherwise
                    # the database is genuinely busy, so re-raise.
                    if _fence is not None:
                        _refuse_if_fenced(_fence)
                    raise
                else:
                    raise
            else:
                opened = True
                # #110 review, round 8 (storage/base.py, review-o-tron
                # Low): the invariant behind this comparison -- no
                # other thread can commit on this connection between
                # this read and the post-call check -- holds ONLY
                # because the decorator holds self._lock (an RLock) for
                # the whole call. If a decorated method ever runs
                # without the store lock (or a connection is ever
                # shared across stores), a concurrent commit would
                # advance total_changes and leave an empty transaction
                # open, leaking the RESERVED lock.
                changes_before = conn.total_changes
                if _fence is not None:
                    _refuse_if_fenced(_fence, conn)
        finally:
            if _prev_busy is not None:
                try:
                    conn.execute(
                        f"PRAGMA busy_timeout = {int(_prev_busy)}")
                except sqlite3.Error:
                    pass
    try:
        result = fn(obj, *a, **k)
    except BaseException:
        _rollback_thread_conn(obj)
        raise
    if (opened and conn is not None and conn.in_transaction
            and conn.total_changes == changes_before):
        _rollback_thread_conn(obj)
    return result


def _rolls_back(fn):
    """gh #50: one owner for write-transaction hygiene (Store._conn).

    A raise between a write method's first INSERT and its commit left
    that thread's connection holding the WAL write transaction open
    forever; every other connection's writes then died 'database is
    locked' until the process restarted (2026-11-16 incident). Roll
    THIS thread's transaction back on any raise, then re-raise: the
    caller still sees the original error, and rollback on a clean
    connection is a no-op. Apply to every method that writes.

    #97: also the write fence's enforcement seam. Before a write method
    runs any SQL, an active fence refuses it with WriteFencedError --
    never applied, never spooled. The check is lazy (``server.write_fence``
    is imported here, never at module top: storage/base.py must not
    import the updater package at import time) and fail-open only when
    the fence module itself cannot be imported at all. Boot-time
    schema/heal writes are exempt (``self._fence_exempt_local.active``,
    set on the __init__ thread only while Store.__init__ runs
    _create_schema): a restarted server must be able to heal its own
    interrupted turns or it can never pass its health check, and the
    heals are idempotent, so a rollback that reverts them loses
    nothing -- the next boot re-heals. Thread-local (#110 review,
    round 8): a shared flag would let another thread's decorated
    write bypass the fence while __init__ was still running.

    The whole write runs under ``self._lock`` (an RLock: the methods
    re-acquire it for their own SQL, and ``session_user`` calls
    decorated methods while holding it), so the fence re-check and the
    write transaction in :func:`_fenced_call` are atomic with respect
    to the updater's drain -- see that function's docstring for the
    race it closes.
    """

    @functools.wraps(fn)
    def inner(self, *a, **k):
        # #110 review, round 8: thread-local -- only the __init__ thread
        # is exempt, and only while it runs _create_schema. A missing
        # local (an object that never ran Store.__init__) reads as
        # not-exempt, never as exempt.
        if getattr(getattr(self, "_fence_exempt_local", None),
                   "active", False):
            try:
                return fn(self, *a, **k)
            except BaseException:
                _rollback_thread_conn(self)
                raise
        lock = getattr(self, "_lock", None)
        if lock is None:
            return _fenced_call(self, fn, a, k)
        with lock:
            return _fenced_call(self, fn, a, k)

    return inner


_FEED_SCHEMA = """CREATE TABLE IF NOT EXISTS feed_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                chat_id INTEGER,
                title TEXT NOT NULL,
                body TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL CHECK (
                    kind IN ('work_done','found','alert','digest','needs_you','post')),
                important INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                seen_at REAL,
                ref_id INTEGER,
                actionable INTEGER NOT NULL DEFAULT 0,
                dismissed_at REAL,
                deliver_at REAL,
                sources TEXT,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )"""

#: Every feed row's columns, in the order the store hands them back.
_FEED_COLS = ("id, user_id, chat_id, title, body, kind, important, "
              "created_at, seen_at, ref_id, actionable, dismissed_at, "
              "deliver_at, sources")
