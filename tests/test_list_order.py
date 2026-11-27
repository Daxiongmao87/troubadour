"""Newest-first lists are newest-first even when timestamps tie.

``created_at`` has one-second resolution, and a burst of inserts (an agent adding
ideas, a script, a fast test) lands several rows in the same second. The lists
ordered by ``created_at DESC`` alone, so those rows came back in whatever order
SQLite felt like; a suite that seeded 24 ideas passed on a fast machine (one second,
a lucky tie order) and clicked the wrong card on a slow one. Expected value, written
first: with every timestamp equal, each list returns the row inserted last first.
"""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:150]}")


store = Store(os.path.join(tempfile.mkdtemp(prefix="tborder-",
                                            dir=os.environ.get("TMPDIR") or None), "d.db"))
Store._now = staticmethod(lambda: 1_700_000_000)          # every insert lands in the same second
uid = store.create_user("order@t.co", "secret1")

for n in range(5):
    store.goal_add(uid, f"goal {n}")
    store.idea_add(uid, f"idea {n}", "")
    store.artifacts_add(uid, None, f"artifact {n}", "md", f"p{n}.md")
for n in range(5, 8):
    store.idea_add(uid, f"never {n}", "")
for idea in store.idea_list(uid):
    if idea["title"].startswith("never"):
        store.set_state(uid, idea["id"], "dismissed")

newest_first = lambda rows, prefix: [r["title"] for r in rows if r["title"].startswith(prefix)]
check("goals: newest first on a tie",
      newest_first(store.goal_list(uid), "goal") == [f"goal {n}" for n in (4, 3, 2, 1, 0)],
      str(newest_first(store.goal_list(uid), "goal")))
check("ideas: newest first on a tie",
      newest_first(store.idea_list(uid), "idea") == [f"idea {n}" for n in (4, 3, 2, 1, 0)],
      str(newest_first(store.idea_list(uid), "idea")))
check("dismissed ideas: newest first on a tie",
      [r["title"] for r in store.idea_dismissals(uid)] == ["never 7", "never 6", "never 5"],
      str([r["title"] for r in store.idea_dismissals(uid)]))
check("artifacts: newest first on a tie",
      [r["title"] for r in store.artifacts_list(uid)] == [f"artifact {n}" for n in (4, 3, 2, 1, 0)],
      str([r["title"] for r in store.artifacts_list(uid)]))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
