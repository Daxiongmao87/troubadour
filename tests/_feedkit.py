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
