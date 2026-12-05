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
import re
import secrets
import sqlite3
import time


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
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
    schema/heal writes are exempt (``self._fence_exempt``, set while
    Store.__init__ runs _create_schema): a restarted server must be
    able to heal its own interrupted turns or it can never pass its
    health check, and the heals are idempotent, so a rollback that
    reverts them loses nothing -- the next boot re-heals.
    """

    @functools.wraps(fn)
    def inner(self, *a, **k):
        if not getattr(self, "_fence_exempt", False):
            try:
                from server import write_fence as _fence
            except ImportError:
                _fence = None
            if _fence is not None:
                fence = _fence.write_fence_active()
                if fence is not None:
                    _fence.note_refused_write()
                    retry = int(float(fence.get("fence_until") or 0) - time.time())
                    raise WriteFencedError(
                        "Writes are paused while the server updates "
                        f"(job {fence.get('job_id')}); this write was refused, "
                        "not applied -- retry after the update completes.",
                        retry_after_s=retry if retry > 0 else 60,
                    )
        try:
            return fn(self, *a, **k)
        except BaseException:
            conn = getattr(self._local, "conn", None)
            if conn is not None:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass  # never mask the original failure
            raise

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
