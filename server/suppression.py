"""Topics the user marked "Never": one suppression rule (gh #69).

Both proactive writers consult this module — feed_posts.generate()
picks post topics, interests.distill() decides what becomes an active
interest — and they share exactly one rule, which lives here: an idea
dismissed with "Never" suppresses any text that mentions its title
(casefolded substring). Keeping the matcher in one place is the point;
a second copy would drift the moment one consumer needs different
matching.
"""
import re


def titles(store, user_id, limit=20):
    """Titles of the account's dismissed ideas, newest first.

    Blank titles are skipped so a malformed row cannot suppress
    every topic (an empty string is a substring of everything).
    """
    return [row["title"] for row in store.idea_dismissals(user_id)[:limit]
            if row["title"].strip()]


#: Words that carry no subject. Dropped before two topics are compared.
_STOP = frozenset(
    "a an the of and or to in on for with by from at as is are be how why "
    "what whether that this it its their about versus vs including include "
    "into over under after before should".split())
_ALIASES = {"troubador": "troubadour", "tröbadour": "troubadour"}


def topic_tokens(text):
    """The subject words of a topic: casefolded, de-pluralised, no stopwords.

    "atlas.app UX sweep, missing user journeys" and "UX sweep of the atlas.app
    user journeys" reduce to nearly the same set; that is the whole idea.
    """
    out = set()
    for word in re.findall(r"[^\W_]+", (text or "").casefold()):
        word = _ALIASES.get(word, word)
        if word in _STOP:
            continue
        for suffix in ("ing", "ed", "es", "s"):
            if len(word) > len(suffix) + 3 and word.endswith(suffix):
                word = word[:-len(suffix)]
                break
        out.add(word)
    return out


def similar(a, b, threshold=0.5):
    """True when two topics name the same subject in different words.

    Jaccard overlap of their subject words. A one-word topic must match
    exactly: with so few words overlap proves nothing. Exact (topic, kind)
    uniqueness already caught identical strings; this catches the
    paraphrases the model produces night after night (one real account
    held three pairs of them).
    """
    ta, tb = topic_tokens(a), topic_tokens(b)
    if not ta or not tb:
        return False
    if len(ta) < 2 or len(tb) < 2:
        return ta == tb
    return len(ta & tb) / len(ta | tb) >= threshold


def hits(text, never):
    """True when text mentions a suppressed topic (casefolded)."""
    folded = (text or "").casefold()
    return any(topic and topic.casefold() in folded for topic in never)


def _prefs_lines(text, heading):
    """Body lines of one ``## heading`` section of the consent file, up to
    the next heading. Blank lines and ``(parenthetical guidance)`` are not
    topics: the shipped template guides without scheduling or denying
    anything."""
    out = []
    inside = False
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            inside = stripped.casefold().startswith(heading)
            continue
        if not inside or not stripped:
            continue
        if stripped.startswith("(") and stripped.endswith(")"):
            continue
        out.append(stripped)
    return out


def prefs_never(text):
    """Topics the consent file lists under its Never section (gh #67),
    casefolded."""
    return [t.casefold() for t in _prefs_lines(text, "## never tell me about")]


def prefs_tell(text):
    """What the owner wrote under "Tell me about", as written: the topics the
    Feed is to research first."""
    return _prefs_lines(text, "## tell me about")


def never_list(store, user_id):
    """Everything the account refuses: ideas dismissed with "Never",
    Feed cards it reported, plus the consent file's Never section
    (gh #69 + gh #67). Proactive writers consult this one list, never
    the sources apart."""
    topics = (titles(store, user_id) + store.feed_reported_titles(user_id)
              + prefs_never(
                  store.memory_read(user_id, "PROACTIVE_PREFERENCES")))
    seen = []
    for topic in topics:
        topic = (topic or "").strip()
        if topic and topic not in seen:
            seen.append(topic)
    return seen
