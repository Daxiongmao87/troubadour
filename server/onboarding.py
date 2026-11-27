"""The first Feed: the cards a new account opens onto.

the reference app's Feed does not start empty. A new account finds a short set of
agent-authored cards that explain the product's own surfaces (the Feed
prompt, Ideas, Goals, the agent's computer, the main chat) before any
tailored post exists, and they stay at the bottom as the feed fills
(gh #57/#61). Troubadour writes the same kind of set, in its own words
and about its own tabs.

The cards are filed already SEEN: they are a welcome, not news, so the
Feed tab's badge stays for what the agent writes later. They are
ordinary ``post`` rows afterwards — the reader can heart, Discuss,
Report or Delete any of them.

Seeded at registration (server/routes.py) and, for an account that
predates this module and has never had a post card, at its first nightly
review (server/feed_posts.py). One home for the copy: this file.
"""
from __future__ import annotations

#: (title, body, actionable) in the order a reader meets them, top of
#: the Feed first. ``actionable`` cards offer "Let's do it" as well as
#: Discuss.
CARDS = (
    ("Your Feed is just getting started",
     "New posts will show up here as we get to know each other. They "
     "come from our conversations, your goals, and whatever you put in "
     "the prompt above.", False),
    ("Shape this page with the prompt at the top",
     "Tell me which topics you care about and the tone you like, and "
     "I'll write to that every time I post here. Change it whenever "
     "you like.", False),
    ("The Ideas tab is full of things I can do for you",
     "When I spot something worth doing I save it there, and you can "
     "add your own. Pick one and I'll help turn it into a plan, a "
     "goal or a scheduled task.", True),
    ("Track what matters on the Goals tab",
     "Ask me to keep an eye on a package, a price, a page or a habit. "
     "I'll watch in the background and tell you when something changes "
     "or needs your attention.", True),
    ("I have my own computer, and I can work while you're away",
     "I work in a private desktop you can watch or take over at any "
     "time. Anything I make for you is kept in the Library.", False),
    ("Come back soon to see what's new",
     "The more we talk, the more this page fills with posts written for "
     "you. If you already know what you care about, tell me in the chat. "
     "That's the fastest way to shape it.", False),
)


def seed(store, user_id, deliver_at=None):
    """File the onboarding set for an account and return the new rows.

    Inserted last-to-first so the first card of :data:`CARDS` carries
    the newest id and heads the Feed (the Feed reads newest first).
    """
    rows = [store.feed_add(user_id, "post", title, body,
                           actionable=actionable, deliver_at=deliver_at,
                           seen=True)
            for title, body, actionable in reversed(CARDS)]
    return rows[::-1]
