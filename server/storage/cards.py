"""Card submission single-flight state (gh #101).

The ``validate_only`` preflight in :mod:`server.card_routes` used to
persist nothing: two concurrent submissions of the same card could both
pass preflight while the first settled, and the loser had already
rotated the vault entry via PUT before its final call learned the card
was settled (409). The final call's re-check kept the duplicate event
out of the log, but the vault then held the loser's value under a name
the settled event said the winner stored.

This mixin closes the race at the preflight, with a ``card_seq``-scoped
idempotency token:

* the preflight claims a short-lived reservation for
  ``(chat_id, card_seq)`` and returns the token; a second preflight
  while one is live fails 409, so the loser never reaches its vault PUT;
* a secret-bearing final call must present the live token, so a caller
  that skipped the preflight cannot vault-then-409 either;
* the settle itself is conditional (``card_action_append_once``): the
  already-settled check and the append run under the store lock in one
  transaction, so two concurrent final calls cannot both persist a
  ``card_action`` event.

Reservations expire (``CARD_RESERVATION_TTL_S``): an abandoned
preflight -- tab closed, vault PUT failed -- frees the card for a
retry instead of bricking it, and the final call releases its
reservation on every terminal path (settle, vault-missing, paused).
The token is stored as a sha256 hash, like session tokens. One row
per ``(chat_id, card_seq)``; the PRIMARY KEY plus the
``WHERE NOT EXISTS`` insert make the claim atomic across threads and
processes, with no single-process assumption.
"""
from __future__ import annotations

import hmac
import json
import time

from .base import _rolls_back

#: How long a ``validate_only`` preflight holds the card (gh #101).
#: Long enough for the browser's preflight -> vault PUT -> final call
#: round trip (normally < 2 s); short enough that an abandoned
#: preflight frees the card for a retry within a minute.
CARD_RESERVATION_TTL_S = 60


class CardsMixin:
    """``card_seq``-scoped submission reservations + atomic settle."""

    @_rolls_back
    def card_reservation_claim(self, chat_id, card_seq, token_hash, *,
                               ttl_s=CARD_RESERVATION_TTL_S, now=None):
        """Atomically claim the single-flight reservation for a card.

        Returns ``True`` when this caller now holds the reservation,
        ``False`` when a live one already exists. An expired
        reservation is reclaimed first, so an abandoned preflight
        never bricks the card past the TTL.
        """
        now = time.time() if now is None else float(now)
        with self._lock:
            self._conn.execute(
                "DELETE FROM card_reservations WHERE chat_id = ? "
                "AND card_seq = ? AND expires_at <= ?",
                (int(chat_id), int(card_seq), now))
            cur = self._conn.execute(
                "INSERT INTO card_reservations "
                "(chat_id, card_seq, token_hash, expires_at, created_at) "
                "SELECT ?, ?, ?, ?, ? WHERE NOT EXISTS ("
                "SELECT 1 FROM card_reservations WHERE chat_id = ? "
                "AND card_seq = ? AND expires_at > ?)",
                (int(chat_id), int(card_seq), token_hash, now + ttl_s,
                 now, int(chat_id), int(card_seq), now))
            self._conn.commit()
            return cur.rowcount == 1

    def card_reservation_check(self, chat_id, card_seq, token_hash, *,
                               now=None):
        """``True`` when the card's reservation is live and held by ``token_hash``."""
        # #116 review: read under the store lock like every sibling
        # method — the module's invariant is "under the store lock",
        # and a lock-free read could observe torn state if a future
        # refactor batches reads inside a write path.
        now = time.time() if now is None else float(now)
        with self._lock:
            row = self._conn.execute(
                "SELECT token_hash FROM card_reservations WHERE chat_id = ? "
                "AND card_seq = ? AND expires_at > ?",
                (int(chat_id), int(card_seq), now)).fetchone()
            if row is None:
                return False
            return hmac.compare_digest(str(row[0]), str(token_hash))

    @_rolls_back
    def card_reservation_release(self, chat_id, card_seq):
        """Drop the card's reservation, if any. Idempotent: a settled
        card needs no reservation, and a retry after a failed final
        call must be able to preflight again at once."""
        with self._lock:
            self._conn.execute(
                "DELETE FROM card_reservations WHERE chat_id = ? "
                "AND card_seq = ?",
                (int(chat_id), int(card_seq)))
            self._conn.commit()

    @_rolls_back
    def card_action_append_once(self, chat_id, card_seq, payload):
        """Append the ``card_action`` event only if the card is unsettled.

        The already-settled check and the append run under the store
        lock in one transaction, so two concurrent final calls cannot
        both settle the same card (gh #101: the conditional settle).
        Returns the appended row (the ``events_append`` shape), or
        ``None`` when another call already settled the card.
        """
        with self._lock:
            existing = self._conn.execute(
                "SELECT 1 FROM events WHERE chat_id = ? "
                "AND type = 'card_action' "
                "AND json_extract(payload, '$.card_seq') = ? LIMIT 1",
                (int(chat_id), int(card_seq))).fetchone()
            if existing is not None:
                return None
            # Same append as events_append, inlined: that method
            # commits its own transaction, which would end this one
            # before the check and the append commit together.
            seq = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM events "
                "WHERE chat_id = ?", (int(chat_id),)).fetchone()[0]
            now = self._now()
            cur = self._conn.execute(
                "INSERT INTO events (chat_id, seq, type, payload, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                (int(chat_id), seq, "card_action", json.dumps(payload),
                 now))
            self._conn.execute(
                "UPDATE chats SET updated_at = ? WHERE id = ?",
                (now, int(chat_id)))
            self._conn.commit()
        return {"id": cur.lastrowid, "chat_id": int(chat_id), "seq": seq,
                "type": "card_action", "payload": payload,
                "created_at": now}
