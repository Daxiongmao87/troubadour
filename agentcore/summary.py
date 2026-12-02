"""The persisted summary: its marker, its sizing, its clamp.

One home for the marker text the fold's head carries and the rules
that bound the summary -- its share of the window, its floor and
ceiling, and the hard ceiling on what gets stored. Depends only on
agentcore.context.
"""
import re

from .context import _window

#: The marker text the fold's head carries. One owner: the fit has to
#: recognise the summary row to be able to shrink it.
_SUMMARY_PREFIX = "[Summary of the earlier conversation]\n"


# gh #62: the summary's own share of the window, and its bounds. A
# summary is only worth writing if it is much smaller than what it
# replaces.
#
# The summary replaces the oldest ~80% of the conversation, so it has to be able
# to hold what that 80% decided and built: a few thousand tokens on a big
# window, not the 2048 the first version allowed (which on a 262k window is
# under 1% and made every chained fold lose more of the history).
_SUMMARY_TOKENS_SHARE = 0.12
_SUMMARY_TOKENS_FLOOR = 256
_SUMMARY_TOKENS_CEIL = 12288

#: The newest slice of the conversation kept word for word (the Pareto split):
#: only the older remainder is summarised.
TAIL_SHARE = 0.20
#: When the first summary still leaves the request over budget, the tail shrinks.
TAIL_SHARES = (TAIL_SHARE, 0.10)
#: Room the summariser gets beyond the summary itself: its scratchpad and, on a
#: reasoning model, its thinking. Without it the cap is spent before the summary
#: begins (a summary that ends mid-sentence).
_SUMMARY_HEADROOM_TOKENS = 4096

_FORMAT = (
    "First think inside <analysis>...</analysis> (keep it under 300 words; it is "
    "discarded). Then write the memory inside <summary>...</summary>, using "
    "exactly these sections, in this order. Fill every section or write 'none':\n"
    "1. Intent: what the user is trying to achieve overall, any change of "
    "direction, and their explicit requests and corrections, the important ones "
    "as short verbatim quotes.\n"
    "2. Decisions and constraints: what was decided and why; rules and "
    "preferences the user stated, including every 'do not'. Mark a decision "
    "superseded when a later one replaced it.\n"
    "3. Work done and current state: what was built, changed or verified, with "
    "outcomes and numbers.\n"
    "4. Files, commands and identifiers: exact paths, commands, URLs, hosts, "
    "ports, ids, versions, commit hashes, error strings, and what each is for.\n"
    "5. Errors and fixes: what failed, why, how it was fixed, and what is still "
    "broken.\n"
    "6. Open questions and pending tasks: everything asked or promised and not "
    "yet done.\n"
    "7. Where it left off: what was being worked on at the very end of this "
    "part, and the next step, with a verbatim quote of the user's most recent "
    "request in it.\n\n"
    "Rules: keep exact identifiers exactly; prefer facts that matter for the "
    "work still to be done over a play-by-play; never state anything the "
    "conversation does not show; no preamble, no commentary outside the tags.")

SUMMARIZE_SYS_FRESH = (
    "You write the memory an assistant will rely on after the part of its "
    "conversation shown to you is removed. It will continue the work from your "
    "memory alone, so write for someone who cannot ask you anything.\n\n"
    + _FORMAT)

SUMMARIZE_SYS_UPDATE = (
    "You maintain the memory an assistant relies on after older parts of its "
    "conversation were removed. The first message below is the CURRENT MEMORY; "
    "the messages after it are a NEW PART of the conversation that is about to "
    "be removed too. Update the memory: keep every still-true fact from the "
    "current memory, fold in what the new part adds, replace what it supersedes "
    "(say that the earlier decision was superseded), and drop only what is "
    "obsolete. Do not rewrite the memory from scratch: whatever the new part "
    "does not change must survive exactly.\n\n" + _FORMAT)

SUMMARIZE_ASK_FRESH = ("Write the memory for the conversation above, now. "
                       "<analysis> first, then the <summary> with its seven "
                       "sections.")
SUMMARIZE_ASK_UPDATE = ("Update the current memory with the new part of the "
                        "conversation above and return the whole updated "
                        "memory: <analysis> first, then the <summary> with its "
                        "seven sections.")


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


_SUMMARY_BLOCK = re.compile(r"<summary>(.*?)</summary>", re.S)


def extract_summary(text, finish_reason=None):
    """The memory out of a summariser reply: ``(text, complete)``.

    The reply is ``<analysis>`` (discarded) then ``<summary>``. ``complete`` is
    False when the reply was cut off before the summary closed, or the endpoint
    says it stopped on its length limit with no closing tag: a cut-off summary is
    never stored (the live one ended mid-sentence and was kept). A reply that
    ignored the tags is taken whole only when it was not cut off.
    """
    text = text or ""
    m = _SUMMARY_BLOCK.search(text)
    if m and m.group(1).strip():
        return m.group(1).strip(), True
    cut = finish_reason == "length" or "<summary>" in text
    if "<summary>" in text:
        text = text.split("<summary>", 1)[1]
    elif "</analysis>" in text:
        text = text.split("</analysis>", 1)[1]
    text = text.strip()
    return (text, False) if cut or not text else (text, True)
