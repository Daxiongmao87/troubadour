"""Feed gate: single writer helper for proactive feed items."""
import json

def _deps():
    from . import deps
    return deps


def _settings(user_id):
    return _deps().store.settings_get(user_id)


def feed_post(user_id, kind, title, body, chat_id=None, important=False,
              ref_id=None, deliver_at=None):
    """Honor per-user ``proactive`` setting; return row or None.

    gh #67: ``deliver_at`` queues the row -- composed now, visible when
    the quiet window ends; the dial decides existence, the queue only
    visibility.
    """
    deps = _deps()
    try:
        settings = deps.store.settings_get(user_id)
    except Exception:
        return None
    proactive = settings.get("proactive", "only-important")
    if proactive == "off":
        return None
    if proactive == "only-important" and not bool(important):
        return None
    return deps.store.feed_add(user_id, kind, title, body, chat_id=chat_id,
                              important=bool(important), ref_id=ref_id,
                              deliver_at=deliver_at)


__all__ = ["feed_post"]
