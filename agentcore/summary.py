"""The persisted summary: its marker, its sizing, its clamp.

One home for the marker text the fold's head carries and the rules
that bound the summary -- its share of the window, its floor and
ceiling, and the hard ceiling on what gets stored. Depends only on
agentcore.context.
"""
from .context import _window

#: The marker text the fold's head carries. One owner: the fit has to
#: recognise the summary row to be able to shrink it.
_SUMMARY_PREFIX = "[Summary of the earlier conversation]\n"


# gh #62: the summary's own share of the window, and its bounds. A
# summary is only worth writing if it is much smaller than what it
# replaces.
_SUMMARY_TOKENS_SHARE = 0.10
_SUMMARY_TOKENS_FLOOR = 256
_SUMMARY_TOKENS_CEIL = 2048


def _summary_head(summary):
    """The persisted summary as the head message before the window.

    Kept out of the replayed list itself: run_turn prepends the
    whole head (system + summary) and derives the image-attach index
    from head length, so a summary that slipped inside the replayed
    window would shift that index and glue the parts onto the wrong
    turn (issue #49 trap (a))."""
    if not summary:
        return []
    return [{"role": "user",
             "content": _SUMMARY_PREFIX + str(summary.get("text") or "")}]


def _is_summary_head(m) -> bool:
    """The fold's own head row, recognised by the marker it carries.

    One owner for the test, because the floor and the ladder both have to
    give the same answer about the same row."""
    c = m.get("content")
    return isinstance(c, str) and c.startswith(_SUMMARY_PREFIX)


def _summary_tokens(cfg):
    """Tokens the summariser may spend on its own answer (gh #62).

    The budget bounds what the summariser READS; nothing bounded what it
    wrote BACK, so a chatty summary could come back barely smaller than
    the history it replaced and the fold would land with the request
    still over budget -- a compaction that did not compact. A tenth of
    the window, clamped, keeps the summary a fraction of the space it
    frees; an unresolved window gets the floor.
    """
    window = _window(cfg)
    if not window:
        return _SUMMARY_TOKENS_FLOOR
    return max(_SUMMARY_TOKENS_FLOOR,
               min(int(window * _SUMMARY_TOKENS_SHARE),
                   _SUMMARY_TOKENS_CEIL))


def _clamp_summary(text, cap_chars):
    """Hard ceiling on the summary that gets stored (gh #62).

    ``max_tokens`` is a request, not a guarantee -- an endpoint can
    ignore it -- so the fold's own promise is kept here. The cut prefers
    the last whole sentence inside the cap over a severed clause.

    Returns ``(text, clamped)``.
    """
    if cap_chars <= 0 or len(text) <= cap_chars:
        return text, False
    cut = text[:cap_chars]
    for stop in (". ", ".\n", "! ", "? ", "\n"):
        i = cut.rfind(stop)
        if i > cap_chars * 0.5:
            return cut[:i + len(stop)].rstrip(), True
    return cut.rstrip(), True
