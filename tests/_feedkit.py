"""Shared Feed fixtures for the suites that count rows.

Registering an account now files the onboarding set (server/onboarding.py:
six seen ``post`` cards). Suites that register through the API and then
assert on the EXACT rows they seed call :func:`drop_onboarding` first, so
their expectations stay about their own rows; the set itself is pinned in
tests/test_feed_onboarding.py.
"""


def drop_onboarding(store, user_id):
    """Dismiss every feed row the account was registered with."""
    for row in store.feed_list(user_id):
        store.feed_set_dismissed(user_id, row["id"], True)


def post(store, user_id, title, body="body", **kw):
    """A Feed-tab post: researched, so it cites a source (the tab shows
    researched posts and the welcome cards only; everything else is a
    notification)."""
    return store.feed_add(user_id, "post", title, body,
                          sources=[{"title": title, "url": f"https://news.example/{abs(hash(title))}"}],
                          **kw)


#: A page of realistic length: the Feed offers the writer only pages that read
#: to at least RESEARCH_EXCERPT_MIN_CHARS.
ARTICLE = ("Something new happened. " + "The project announced a new version this week, "
           "with a faster loader, a smaller memory footprint and a changed default. " * 6)


def research_on(config, research, store, user_id, topic="local llm models",
                url="https://news.example/item"):
    """Make the Feed writer run: a search is configured, the account follows a
    topic, and the search returns one item at ``url`` (cards must cite it)."""
    config.SEARCH, config.SEARCH_URL = "ddgs", "http://search.invalid"
    import time
    store.interest_state(user_id, topic, int(time.time()))
    research.search = lambda q, limit=6: [{"title": "An item", "url": url,
                                           "snippet": "Something new happened.",
                                           "published": "2026-11-29"}]
    research.fetch_excerpt = lambda u: {"title": "An item", "text": ARTICLE,
                                        "image": ""}
    return url
