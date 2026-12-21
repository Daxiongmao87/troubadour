"""Inferred interests: recorded, merged, retired, and their watch pages.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""

import json
import time

from .base import (
    StoreError,
    _rolls_back,
)


#: expires_at of a watch the owner made by hand and never retired.
_NEVER = 253402300799  # 9999-12-31


class InterestsMixin:
    """What the agent has inferred from chats (gh #56/#69)."""

    #: Keep the newest evidence plus a different-day witness when needed.
    INTEREST_EVIDENCE_MAX = 8

    INTEREST_TTL_S = 30 * 86400

    @classmethod
    def _merge_evidence(cls, old, new, *, kind):
        """Keep the newest unique refs without erasing proof of repetition."""
        seen, out = set(), []
        for item in sorted(list(new) + list(old),
                           key=lambda e: (e["created_at"], e["seq"]),
                           reverse=True):
            key = (item["chat_id"], item["seq"])
            if key not in seen:
                seen.add(key)
                out.append(item)
        kept = out[:cls.INTEREST_EVIDENCE_MAX]
        if kind != "watch" and len(out) > len(kept) and cls._evidence_days(kept) == 1:
            day = int(kept[0]["created_at"]) // 86400
            witness = next((ref for ref in out[len(kept):]
                            if int(ref["created_at"]) // 86400 != day), None)
            if witness is not None:
                kept[-1] = witness
        return kept

    @staticmethod
    def _evidence_days(evidence):
        return len({int(e["created_at"]) // 86400 for e in evidence})

    @_rolls_back
    def interest_record(self, user_id, topic, kind, state, evidence, now, source=""):
        """Record a grounded interest, merging with what the row already holds.

        A row seen again keeps its history: evidence is unioned (newest
        first, capped, retaining a different-day witness), expiry follows
        the newest message, and a "tentative" re-derivation never demotes an
        active row. For non-watches, two distinct UTC days of evidence can
        make a topic active on its first or a later observation.
        A watch with no page to read stays dormant (nothing to watch).
        An explicit retirement is preserved.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT id, state, evidence, source FROM interests "
                "WHERE user_id = ? AND topic = ? AND kind = ?",
                (user_id, topic, kind)).fetchone()
            if row is None:
                merged = self._merge_evidence([], evidence, kind=kind)
                if kind != "watch" and self._evidence_days(merged) >= 2:
                    state = "active"
                self._conn.execute(
                    "INSERT INTO interests (user_id, topic, kind, state, "
                    "evidence, created_at, expires_at, source) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (user_id, topic, kind, state,
                     json.dumps(merged), now,
                     max(e["created_at"] for e in evidence) + self.INTEREST_TTL_S,
                     source))
            elif row["state"] != "retired":
                merged = self._merge_evidence(json.loads(row["evidence"]), evidence, kind=kind)
                new_source = source or row["source"]
                promotable = kind != "watch" and self._evidence_days(merged) >= 2
                new_state = ("active" if "active" in (row["state"], state)
                             or promotable else "dormant")
                if kind == "watch" and not new_source:
                    new_state = "dormant"
                self._conn.execute(
                    "UPDATE interests SET state = ?, evidence = ?, source = ?, "
                    "expires_at = ? WHERE id = ?",
                    (new_state, json.dumps(merged), new_source,
                     max(e["created_at"] for e in merged) + self.INTEREST_TTL_S,
                     row["id"]))
            self._conn.commit()

    @_rolls_back
    def interest_merge(self, user_id, keep_id, drop_id):
        """Fold one interest into another and delete it (a paraphrase pair).

        The kept row (the older one) holds both evidence lists and the
        stronger state; the dropped row goes away outright -- it was a
        duplicate, not something the person removed, so it must not
        linger as a "removed" topic.
        """
        with self._lock:
            rows = {r["id"]: r for r in self._conn.execute(
                "SELECT id, kind, state, evidence, source, expires_at FROM interests "
                "WHERE user_id = ? AND id IN (?, ?) AND state != 'retired'",
                (user_id, keep_id, drop_id)).fetchall()}
            if len(rows) != 2:
                return False
            kept = rows[keep_id]
            dropped = rows[drop_id]
            merged = self._merge_evidence(json.loads(kept["evidence"]),
                                          json.loads(dropped["evidence"]), kind=kept["kind"])
            promotable = kept["kind"] != "watch" and self._evidence_days(merged) >= 2
            state = ("active" if "active" in (kept["state"], dropped["state"])
                     or promotable else "dormant")
            # a topic the owner stated keeps its own, long expiry
            expires = (kept["expires_at"] if kept["source"] == "owner"
                       else max((e["created_at"] for e in merged), default=0)
                       + self.INTEREST_TTL_S)
            self._conn.execute(
                "UPDATE interests SET state = ?, evidence = ?, expires_at = ? "
                "WHERE id = ?", (state, json.dumps(merged), expires, keep_id))
            self._conn.execute("DELETE FROM interests WHERE id = ?", (drop_id,))
            self._conn.commit()
            return True

    def interest_retired_topics(self, user_id, limit=20):
        """Topics the person removed, newest first (they must not return)."""
        rows = self._conn.execute(
            "SELECT topic FROM interests WHERE user_id = ? "
            "AND state = 'retired' ORDER BY id DESC LIMIT ?",
            (user_id, limit)).fetchall()
        return [r["topic"] for r in rows]

    def evidence_excerpts(self, user_id, refs):
        """Message text and chat title for (chat_id, seq) evidence refs.

        Account-scoped through the chat's owner. A ref whose chat or
        message is gone is simply absent from the result.
        """
        out = {}
        for chat_id, seq in refs:
            row = self._conn.execute(
                "SELECT e.payload, c.title FROM events e JOIN chats c "
                "ON c.id = e.chat_id WHERE c.user_id = ? AND e.chat_id = ? "
                "AND e.seq = ? AND e.type = 'user_message'",
                (user_id, chat_id, seq)).fetchone()
            if row:
                text = (json.loads(row["payload"]).get("text") or "").strip()
                out[(chat_id, seq)] = {"excerpt": " ".join(text.split())[:140],
                                       "chat_title": row["title"]}
        return out

    @_rolls_back
    def interest_watch(self, user_id, topic, url, now, ttl_s):
        """Watch one page the user named directly (gh #69 graduation).

        The nightly browser pass reads this row exactly like a
        distilled watch; the difference is provenance — the URL is
        the whole evidence, so the row starts active with empty
        evidence and lives ``ttl_s`` instead of expiring on message
        freshness. A retired topic stays retired: this refuses
        rather than silently overriding that intent.
        """
        with self._lock:
            self._conn.execute(
                "INSERT INTO interests (user_id, topic, kind, state, "
                "evidence, created_at, expires_at, source) "
                "VALUES (?, ?, 'watch', 'active', '[]', ?, ?, ?) "
                "ON CONFLICT (user_id, topic, kind) DO UPDATE SET "
                "state = 'active', source = excluded.source, "
                "expires_at = excluded.expires_at "
                "WHERE interests.state != 'retired'",
                (user_id, topic[:120], now,
                 now + ttl_s if ttl_s > 0 else _NEVER, url))
            row = self._conn.execute(
                "SELECT id, state FROM interests WHERE user_id = ? "
                "AND topic = ? AND kind = 'watch'",
                (user_id, topic[:120])).fetchone()
            self._conn.commit()
            if row is None or row["state"] != "active":
                raise StoreError("that topic is retired; un-retire it "
                                 "before watching it again")
            return row["id"]

    #: An interest the owner stated themselves (kind interest, source 'owner')
    #: does not lapse with chat evidence.
    STATED_TTL_S = 10 * 365 * 86400

    @_rolls_back
    def interest_state(self, user_id, topic, now):
        """The owner says what they want to hear about: an active interest that
        stays until they remove it (re-stating a removed one brings it back)."""
        topic = " ".join(str(topic or "").split())[:120]
        if not topic:
            raise StoreError("say what you want to hear about")
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM interests WHERE user_id = ? AND topic = ? "
                "AND kind = 'interest'", (user_id, topic)).fetchone()
            if row is None:
                cur = self._conn.execute(
                    "INSERT INTO interests (user_id, topic, kind, state, "
                    "evidence, created_at, expires_at, source) "
                    "VALUES (?, ?, 'interest', 'active', '[]', ?, ?, 'owner')",
                    (user_id, topic, now, now + self.STATED_TTL_S))
                rid = cur.lastrowid
            else:
                rid = row["id"]
                self._conn.execute(
                    "UPDATE interests SET state = 'active', source = 'owner', "
                    "expires_at = ? WHERE id = ?",
                    (now + self.STATED_TTL_S, rid))
            self._conn.commit()
            return rid

    @_rolls_back
    def interest_world(self, user_id, topic, now):
        """A subject from the wider world the person follows, inferred from
        their messages for the Feed to research (kind interest, source
        'world'). It lapses like any inferred interest unless seen again, and
        never overrides a topic the person stated or removed."""
        topic = " ".join(str(topic or "").split())[:120]
        if not topic:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT id, state, source FROM interests WHERE user_id = ? "
                "AND topic = ? AND kind = 'interest'", (user_id, topic)).fetchone()
            if row is None:
                cur = self._conn.execute(
                    "INSERT INTO interests (user_id, topic, kind, state, "
                    "evidence, created_at, expires_at, source) "
                    "VALUES (?, ?, 'interest', 'active', '[]', ?, ?, 'world')",
                    (user_id, topic, now, now + self.INTEREST_TTL_S))
                rid = cur.lastrowid
            elif row["state"] == "retired" or row["source"] == "owner":
                rid = row["id"]
            else:
                rid = row["id"]
                self._conn.execute(
                    "UPDATE interests SET state = 'active', expires_at = ?, "
                    "created_at = ?, source = CASE WHEN source = '' THEN "
                    "'world' ELSE source END WHERE id = ?",
                    (now + self.INTEREST_TTL_S, now, rid))
            self._conn.commit()
            return rid

    def interest_list(self, user_id, now):
        """List the account's current interests and their chat evidence."""
        rows = self._conn.execute(
            "SELECT id, topic, kind, state, evidence, created_at, expires_at, source "
            "FROM interests WHERE user_id = ? AND state != 'retired' "
            "AND expires_at > ?", (user_id, now)).fetchall()
        out = [dict(row, evidence=json.loads(row["evidence"])) for row in rows]
        # newest activity first: what the person talked about last leads
        out.sort(key=lambda r: (max((e["created_at"] for e in r["evidence"]),
                                    default=r["created_at"]), r["id"]),
                 reverse=True)
        return out

    @_rolls_back
    def interest_retire(self, user_id, interest_id):
        """Retire an interest owned by this account."""
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE interests SET state = 'retired', evidence = '[]' "
                "WHERE user_id = ? AND id = ? "
                "AND state != 'retired'", (user_id, interest_id))
            if cursor.rowcount:
                self._conn.execute(
                    "DELETE FROM interest_pages WHERE interest_id = ?", (interest_id,))
            self._conn.commit()
            return cursor.rowcount == 1

    def interest_page(self, user_id, interest_id, url):
        """Load an account-owned watch baseline for the same URL."""
        row = self._conn.execute(
            "SELECT p.body FROM interest_pages p JOIN interests i ON i.id = p.interest_id "
            "WHERE i.user_id = ? AND i.id = ? AND p.url = ?",
            (user_id, interest_id, url)).fetchone()
        return row["body"] if row else ""

    @_rolls_back
    def interest_page_save(self, user_id, interest_id, url, body, now):
        """Replace the baseline while the account still watches this URL."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO interest_pages (interest_id, url, body) "
                "SELECT id, source, ? FROM interests WHERE user_id = ? AND id = ? "
                "AND state = 'active' AND source = ? AND expires_at > ? "
                "ON CONFLICT (interest_id) DO UPDATE SET "
                "url = excluded.url, body = excluded.body",
                (body, user_id, interest_id, url, now))
            self._conn.commit()

    def follow_up_sent(self, chat_id, interest_id, update_key=None):
        """Check the durable transcript for an already delivered check-in."""
        return self._conn.execute(
            "SELECT 1 FROM events WHERE chat_id = ? AND type = 'assistant_message' "
            "AND json_extract(payload, '$.follow_up_interest_id') = ? "
            "AND json_extract(payload, '$.follow_up_update_key') IS ? LIMIT 1",
            (chat_id, interest_id, update_key)).fetchone() is not None

    @staticmethod
    def normalize_topic(topic: str) -> str:
        return " ".join(str(topic or "").split()).casefold()

    def feed_topics_seen_set(self, user_id: int) -> set[str]:
        """Return normalized topic keys this user has already seen on the Feed tab."""
        rows = self._conn.execute(
            "SELECT topic_norm FROM feed_topics_seen "
            "WHERE user_id = ? AND seen_at IS NOT NULL",
            (user_id,),
        ).fetchall()
        return {r["topic_norm"] for r in rows}

    @_rolls_back
    def feed_topics_mark_seen(self, user_id: int, topics, now=None) -> int:
        """Mark normalized Feed research topics as seen for ``user_id`` (#34)."""
        ts = float(time.time() if now is None else now)
        norms = []
        seen_local = set()
        for t in (topics or ()):
            key = self.normalize_topic(t)
            if key and key not in seen_local:
                seen_local.add(key)
                norms.append(key)
        if not norms:
            return 0
        with self._lock:
            for key in norms:
                self._conn.execute(
                    "INSERT INTO feed_topics_seen (user_id, topic_norm, seen_at) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT (user_id, topic_norm) DO UPDATE SET "
                    "seen_at = COALESCE(feed_topics_seen.seen_at, excluded.seen_at)",
                    (user_id, key, ts),
                )
            self._conn.commit()
        return len(norms)
