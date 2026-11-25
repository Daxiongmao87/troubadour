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
