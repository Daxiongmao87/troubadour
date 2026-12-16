"""Durable event intake. Callers supply deployment policy, never request fields."""
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass

from .base import MAX_TEXT, StoreError, _rolls_back, _text
from .listeners import ListenerMixin


@dataclass(frozen=True)
class IntakePolicy:
    payload_bytes: int
    pending: int
    per_minute: int

    def __post_init__(self):
        for value in (self.payload_bytes, self.pending, self.per_minute):
            if type(value) is not int or value <= 0:
                raise StoreError("positive event quotas required")


def _digest(value):
    return hashlib.sha256(value.encode()).digest()


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


# Explicit nesting bound: without it the effective limit is the interpreter
# recursion threshold, and a stored ~10k-deep object would choke the future
# dispatcher that traverses it. Ledger: docs/generation-caps.md.
MAX_DEPTH = 100
# Pinned, not derived from the library default: previously issued
# capabilities must keep working across upgrades.
CAPABILITY_BYTES = 32
CAPABILITY_CHARS = 43  # token_urlsafe(32) length


def _depth(obj):
    """Container nesting levels; a scalar at the bottom adds no level."""
    depth, stack = 0, [(obj, 1)]
    while stack:
        node, level = stack.pop()
        if isinstance(node, dict):
            depth = max(depth, level)
            stack.extend((v, level + 1) for v in node.values())
        elif isinstance(node, list):
            depth = max(depth, level)
            stack.extend((v, level + 1) for v in node)
    return depth


def _body(raw, policy, capability):
    if not isinstance(raw, bytes) or len(raw) > policy.payload_bytes:
        raise StoreError("invalid event size")
    try:
        obj = json.loads(raw.decode(), object_pairs_hook=_unique)
        data = json.dumps(obj, allow_nan=False, ensure_ascii=False, separators=(',', ':'))
        data.encode()  # reject unpaired surrogates
        if not isinstance(obj, dict) or _depth(obj) > MAX_DEPTH or capability in data:
            raise ValueError
        return data
    except (ValueError, RecursionError):
        raise StoreError("invalid event object") from None


class TriggersMixin(ListenerMixin):
    @_rolls_back
    def trigger_create(self, user_id, prompt):
        _text(prompt, "task", MAX_TEXT, required=True)
        cap = secrets.token_urlsafe(CAPABILITY_BYTES)
        cur = self._conn.execute(
            "INSERT INTO triggers(user_id, prompt, cap_hash) VALUES(?,?,?)",
            (user_id, prompt, _digest(cap)))
        self._conn.commit()
        return cur.lastrowid, cap

    @_rolls_back
    def webhook_create(self, user_id, prompt):
        _text(prompt, "task", MAX_TEXT, required=True)
        key = secrets.token_urlsafe()
        # A webhook is authorised only by its HMAC over the hook key. Give
        # the trigger a capability hash derived from a discarded token so
        # no one can use the signing key as a local socket capability.
        cap_hash = _digest(secrets.token_urlsafe(CAPABILITY_BYTES))
        cur = self._conn.execute(
            "INSERT INTO triggers(user_id, prompt, cap_hash) VALUES(?,?,?)",
            (user_id, prompt, cap_hash))
        tid = cur.lastrowid
        self._conn.execute("INSERT INTO event_hooks VALUES(?,?)", (tid, key))
        self._conn.commit()
        return tid, key

    def webhook_source(self, trigger_id):
        row = self._conn.execute(
            "SELECT t.user_id,h.signing_key FROM triggers t JOIN event_hooks h "
            "ON h.trigger_id=t.id WHERE t.id=?", (trigger_id,)).fetchone()
        return tuple(row) if row else None

    @_rolls_back
    def webhook_revoke(self, user_id, trigger_id):
        if not self.webhook_source(trigger_id):
            raise StoreError("hook not found")
        self.trigger_delete(user_id, trigger_id)

    def trigger_list(self, user_id):
        rows = self._conn.execute("""
            SELECT t.id,t.prompt,t.active,l.mode,l.url,l.interval,l.failures,l.retry_at,l.rejected,
                (SELECT state FROM listener_log WHERE trigger_id=t.id
                 ORDER BY rowid DESC LIMIT 1) AS last_listener_event
            FROM triggers t LEFT JOIN event_listeners l ON l.trigger_id=t.id
            WHERE t.user_id=? ORDER BY t.id""", (user_id,))
        return [{k: v for k, v in dict(r).items() if v is not None} for r in rows]

    def _trigger(self, user_id, trigger_id):
        row = self._conn.execute(
            "SELECT * FROM triggers WHERE id=? AND user_id=?", (trigger_id, user_id)).fetchone()
        if not row:
            raise StoreError("trigger unavailable")
        return row

    @_rolls_back
    def trigger_update(self, user_id, trigger_id, *, prompt=None, active=None):
        previous = self._trigger(user_id, trigger_id)
        if prompt is not None:
            _text(prompt, "task", MAX_TEXT, required=True)
        if active is not None and type(active) is not bool:
            raise StoreError("invalid trigger state")
        if active and not previous['active'] or prompt is not None:
            self._conn.execute(
                "UPDATE event_listeners SET failures=0,retry_at=0,rejected=0 WHERE trigger_id=?",
                (trigger_id,))
        self._conn.execute("UPDATE triggers SET prompt=coalesce(?,prompt),active=coalesce(?,active) "
                           "WHERE id=? AND user_id=?", (prompt, active, trigger_id, user_id))
        self._conn.commit()

    @_rolls_back
    def trigger_rotate(self, user_id, trigger_id):
        self._trigger(user_id, trigger_id)
        if self.webhook_source(trigger_id):
            raise StoreError("Revoke the webhook and create a new one.")
        cap = secrets.token_urlsafe(CAPABILITY_BYTES)
        self._conn.execute("UPDATE triggers SET cap_hash=? WHERE id=? AND user_id=?",
                           (_digest(cap), trigger_id, user_id))
        self._conn.commit()
        return cap

    @_rolls_back
    def trigger_delete(self, user_id, trigger_id):
        self._trigger(user_id, trigger_id)
        self._conn.execute("DELETE FROM triggers WHERE id=? AND user_id=?", (trigger_id, user_id))
        self._conn.commit()

    @_rolls_back
    def _event_accept(self, user_id, trigger_id, row, event_id, payload, policy, secret):
        """Store one accepted event after its caller checked authorisation."""
        if (not isinstance(event_id, str) or not event_id.strip()
                or not event_id.isprintable() or len(event_id.encode()) > policy.payload_bytes):
            raise StoreError("invalid event ID")
        data = _body(payload, policy, secret)
        return self._enqueue_event(row, _digest(event_id), data, policy, external=True)

    @_rolls_back
    def trigger_test(self, user_id, trigger_id, request_id, policy):
        """An owner can test the evaluation, without impersonating a sender."""
        row = self._trigger(user_id, trigger_id)
        if not row["active"] or self.paused(user_id):
            raise StoreError("trigger paused")
        data = '{"test":true}'
        if len(data.encode()) > policy.payload_bytes:
            raise StoreError("test event exceeds the configured payload size")
        # A source ID must be printable. A test can never consume its receipt.
        return self._enqueue_event(row, _digest("\0" + request_id), data, policy, external=False)

    @_rolls_back
    def _enqueue_event(self, row, key, data, policy, *, external):
        user_id, trigger_id = row["user_id"], row["id"]
        body = _digest(data)
        db = self._conn
        prior = db.execute("SELECT run_id,body_hash FROM trigger_events "
                           "WHERE trigger_id=? AND event_hash=?", (trigger_id, key)).fetchone()
        if prior:
            if body != prior['body_hash']:
                raise StoreError("event ID reused with different data")
            return prior['run_id']
        now = self._now()
        pending = db.execute("SELECT count(*) FROM trigger_events WHERE user_id=? "
                             "AND status IN ('queued','running')", (user_id,)).fetchone()[0]
        # Deleting and recreating a trigger must not reset the account rate.
        recent = db.execute("SELECT count(*) FROM trigger_intake WHERE user_id=? AND received>?",
                            (user_id, now - 60)).fetchone()[0]
        if pending >= policy.pending or recent >= policy.per_minute:
            raise StoreError("event intake busy, retry with the same ID")
        db.execute("DELETE FROM trigger_intake WHERE user_id=? AND received<=?", (user_id, now - 60))
        if external:
            db.execute("UPDATE event_listeners SET failures=0,retry_at=0 WHERE trigger_id=?",
                       (trigger_id,))
        db.execute("INSERT INTO trigger_intake VALUES(?,?)", (user_id, now))
        cur = db.execute("INSERT INTO trigger_events(user_id,trigger_id,event_hash,body_hash,"
                         "received,prompt,payload) VALUES(?,?,?,?,?,?,?)",
                         (user_id, trigger_id, key, body, now, row['prompt'], data))
        db.commit()
        return cur.lastrowid

    @_rolls_back
    def event_receive(self, user_id, trigger_id, capability, event_id, payload, policy):
        """One trigger represents one source. Return the durable run ID on retry."""
        row = self._trigger(user_id, trigger_id)
        if (self.webhook_source(trigger_id)
                or not row['active'] or self.paused(user_id)
                or not isinstance(capability, str)
                or len(capability) != CAPABILITY_CHARS
                or not capability.isascii() or not hmac.compare_digest(
                    _digest(capability), row['cap_hash'])):
            raise StoreError("trigger unavailable")
        return self._event_accept(user_id, trigger_id, row, event_id, payload,
                                  policy, capability)

    @_rolls_back
    def event_receive_webhook(self, user_id, trigger_id, event_id, payload, policy):
        """Accept a signed webhook delivery after the route verified its HMAC."""
        source = self.webhook_source(trigger_id)
        if source is None or source[0] != user_id:
            raise StoreError("trigger unavailable")
        row = self._trigger(user_id, trigger_id)
        if not row['active'] or self.paused(user_id):
            raise StoreError("trigger unavailable")
        return self._event_accept(user_id, trigger_id, row, event_id, payload,
                                  policy, source[1])

    def event_candidate(self, user_id):
        row = self._conn.execute(
            "SELECT e.run_id FROM trigger_events e JOIN triggers t ON t.id=e.trigger_id "
            "WHERE e.user_id=? AND t.active=1 AND e.status='queued' ORDER BY e.run_id LIMIT 1",
            (user_id,)).fetchone()
        return row[0] if row else None

    @_rolls_back
    def event_defer(self, user_id, run_id):
        """Release a reservation only when the engine never started its turn."""
        self._conn.execute("UPDATE trigger_events SET status='queued' "
                           "WHERE user_id=? AND run_id=? AND status='running'", (user_id, run_id))
        self._conn.commit()

    @_rolls_back
    def event_claim(self, user_id, expected=None):
        db = self._conn
        if self.paused(user_id) or db.execute(
                "SELECT 1 FROM trigger_events WHERE user_id=? AND status='running'",
                (user_id,)).fetchone():
            return None
        row = db.execute(
            "SELECT e.run_id,e.user_id,e.trigger_id,e.prompt,e.payload FROM trigger_events e "
            "JOIN triggers t ON t.id=e.trigger_id WHERE e.user_id=? AND t.active=1 "
            "AND e.status='queued' ORDER BY e.run_id LIMIT 1", (user_id,)).fetchone()
        if not row or (expected is not None and row['run_id'] != expected):
            return None
        task = dict(row)
        task['data'] = json.loads(task.pop('payload'))
        db.execute("UPDATE trigger_events SET status='running' WHERE run_id=?", (row['run_id'],))
        db.commit()
        return task

    @_rolls_back
    def event_finish(self, user_id, run_id, status):
        if status not in ('done', 'failed', 'interrupted'):
            raise StoreError("invalid run outcome")
        cur = self._conn.execute(
            "UPDATE trigger_events SET status=?,payload=NULL,prompt=NULL "
            "WHERE user_id=? AND run_id=? AND status='running'", (status, user_id, run_id))
        if not cur.rowcount:
            raise StoreError("no active run")
        self._conn.commit()

    def local_trigger_owners(self):
        return {r[0] for r in self._conn.execute(
            "SELECT DISTINCT t.user_id FROM triggers t LEFT JOIN event_hooks h "
            "ON h.trigger_id=t.id WHERE h.trigger_id IS NULL")}

    def trigger_owners(self):
        """Reopen listener sockets and recover due work after a restart."""
        return dict(self._conn.execute(
            "SELECT t.user_id, max(s.paused=0 AND t.active AND EXISTS(SELECT 1 FROM trigger_events e "
            "WHERE e.user_id=t.user_id AND e.trigger_id=t.id AND e.status='queued')) "
            "FROM triggers t JOIN settings s ON s.user_id=t.user_id "
            "GROUP BY t.user_id"))

    def trigger_status(self, user_id):
        rows = self._conn.execute("""
            SELECT t.id,t.prompt,t.active,
                CASE WHEN h.trigger_id IS NOT NULL THEN 'webhook'
                     ELSE coalesce(l.mode,'script') END AS source,
                l.retry_at,
                (SELECT state FROM listener_log WHERE trigger_id=t.id
                 ORDER BY rowid DESC LIMIT 1) AS lifecycle,
                max(e.received) AS last_event,
                count(CASE WHEN e.status='queued' THEN 1 END) AS queued,
                count(CASE WHEN e.status IN ('failed','interrupted') THEN 1 END) AS failures,
                (SELECT r.status FROM trigger_events r
                 WHERE r.trigger_id=t.id AND r.status!='queued'
                 ORDER BY r.run_id DESC LIMIT 1) AS last_status,
                max(CASE WHEN e.status!='queued' THEN e.run_id END) AS last_run
            FROM triggers t LEFT JOIN trigger_events e ON t.id=e.trigger_id
            LEFT JOIN event_hooks h ON h.trigger_id=t.id
            LEFT JOIN event_listeners l ON l.trigger_id=t.id
            WHERE t.user_id=? GROUP BY t.id ORDER BY t.id""", (user_id,))
        return {"paused": self.paused(user_id), "items": [dict(r) for r in rows]}
