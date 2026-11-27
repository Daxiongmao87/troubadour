"""Topics the user marked "Never": one suppression rule (gh #69).

Both proactive writers consult this module — feed_posts.generate()
picks post topics, interests.distill() decides what becomes an active
interest — and they share exactly one rule, which lives here: an idea
dismissed with "Never" suppresses any text that mentions its title
(casefolded substring). Keeping the matcher in one place is the point;
a second copy would drift the moment one consumer needs different
matching.
"""


def titles(store, user_id, limit=20):
    """Titles of the account's dismissed ideas, newest first.

    Blank titles are skipped so a malformed row cannot suppress
    every topic (an empty string is a substring of everything).
    """
    return [row["title"] for row in store.idea_dismissals(user_id)[:limit]
            if row["title"].strip()]


def hits(text, never):
    """True when text mentions a suppressed topic (casefolded)."""
    folded = (text or "").casefold()
    return any(topic and topic.casefold() in folded for topic in never)


def prefs_never(text):
    """Topics the consent file lists under its Never section (gh #67).

    Casefolded body lines of ``## Never tell me about`` up to the next
    heading. Blank lines and ``(parenthetical guidance)`` are not
    topics: the shipped template guides without denying anything.
    """
    out = []
    inside = False
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            inside = stripped.casefold().startswith(
                "## never tell me about")
            continue
        if not inside or not stripped:
            continue
        if stripped.startswith("(") and stripped.endswith(")"):
            continue
        out.append(stripped.casefold())
    return out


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
