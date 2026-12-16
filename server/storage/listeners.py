"""Persistent listener definitions and lifecycle records."""
from urllib.parse import urlsplit

from .. import config
from .base import StoreError, _rolls_back


def source_fields(source):
    if not isinstance(source, dict) or set(source) - {'mode', 'url', 'interval'}:
        raise StoreError("use mode, url and optional polling interval")
    mode, url, interval = source.get('mode'), source.get('url'), source.get('interval')
    if mode not in ('sse', 'poll') or not isinstance(url, str) or not url.isascii():
        raise StoreError("expected an SSE or polling source")
    try:
        parts = urlsplit(url)
        if (parts.scheme != 'https' or not parts.hostname or parts.username is not None
                or parts.query or parts.fragment or not url.isprintable() or ' ' in url
                or parts.port == 0):
            raise ValueError
    except ValueError:
        raise StoreError("use a public HTTPS URL without credentials, query or fragment") from None
    if mode == 'poll':
        if type(interval) is not int or interval <= 0:
            raise StoreError("polling needs an explicit positive interval in seconds")
    elif interval is not None:
        raise StoreError("SSE does not take a polling interval")
    return mode, url, interval


class ListenerMixin:
    @_rolls_back
    def listener_add(self, uid, tid, source):
        self._trigger(uid, tid)
        self._conn.execute("INSERT INTO event_listeners(trigger_id,mode,url,interval) "
                           "VALUES(?,?,?,?)", (tid, *source_fields(source)))
        self._conn.commit()

    def listener_sources(self):
        return {r['id']: dict(r) for r in self._conn.execute("""
            SELECT t.id,t.user_id,l.mode,l.url,l.interval,l.failures,l.retry_at,l.rejected
            FROM triggers t JOIN event_listeners l ON l.trigger_id=t.id
            JOIN settings s ON s.user_id=t.user_id
            WHERE t.active=1 AND s.paused=0 AND l.rejected=0""")}

    def listener_active(self, uid):
        return bool(self._conn.execute(
            "SELECT 1 FROM event_listeners l JOIN triggers t ON l.trigger_id=t.id "
            "JOIN settings s ON s.user_id=t.user_id "
            "WHERE t.user_id=? AND t.active=1 AND s.paused=0 AND l.rejected=0", (uid,)).fetchone())

    @_rolls_back
    def listener_log(self, tid, state, tick=0):
        row = self._conn.execute(
            "SELECT failures FROM event_listeners WHERE trigger_id=?", (tid,)).fetchone()
        if row is None:
            return
        now = self._now()
        if state == 'disconnected':
            delay = min(tick * (2 ** min(row['failures'], 30)), config.EVENT_RETRY_MAX_S)
            self._conn.execute(
                "UPDATE event_listeners SET failures=failures+1,retry_at=? WHERE trigger_id=?",
                (now + delay, tid))
        elif state == 'closed':
            self._conn.execute(
                "UPDATE event_listeners SET failures=0,retry_at=0 WHERE trigger_id=?", (tid,))
        elif state == 'rejected':
            self._conn.execute(
                "UPDATE event_listeners SET rejected=1,retry_at=0 WHERE trigger_id=?", (tid,))
        self._conn.execute("INSERT INTO listener_log VALUES(?,?,?)", (tid, state, now))
        self._conn.commit()
