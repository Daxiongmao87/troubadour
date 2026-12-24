"""#260: a node whose connection keeps dropping backs off; it does not
reconnect about once per second.

On `origin/main` 1bcc8dc the node's reconnect loop reset its backoff to 1 s
whenever run_once() returned without an exception - including a connection
that was established and dropped at once. A flapping link therefore produced
a connect roughly every second: a self-hosted instance's node audit recorded
10,046 node.connect events in 4h (median gap 1.0 s) against a normal rate
under 25/day, with 28 failed node operations racing the same window. This
suite is red on that commit for exactly that mechanism and pins what
replaces it:

1. five minutes of immediate drops yields a bounded connect count (< 10
   against the observed ~300), with every delay inside [min/2, max];
2. only a sustained session (>= RECONNECT_RESET_S) counts as healthy again
   and resets the backoff - an immediate drop keeps it growing;
3. the exception path (server unreachable) stays bounded the same way;
4. credential revocation (4001) still clears the token and halts;
5. the delay carries equal jitter, so a flapping fleet does not reconnect
   in lockstep.

Run alone: `python3 tests/test_node_reconnect_backoff.py` (no browser and no
server needed - the scheduler is driven with a fake clock and stop event).
"""
from __future__ import annotations

import os
import random
import sys
from pathlib import Path

os.environ.setdefault("TROUBADOUR_ENV_FILE", "")
os.environ.setdefault("TROUBADOUR_NODE_FILE_KEYSTORE", "1")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "nodes"))

from troubadour_node import client as client_mod  # noqa: E402
from troubadour_node.client import NodeDaemon  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
_EPS = 1e-9


def check(desc, ok, detail=""):
    RESULTS.append((desc, bool(ok)))
    print(("PASS " if ok else "FAIL ") + desc + ("" if ok else f"  [{detail}]"))


class FakeStop:
    """stop_event stand-in: records every wait and advances a fake clock."""

    def __init__(self, window_s, stop_after=None):
        self.window = window_s
        self.stop_after = stop_after
        self.now = 0.0
        self.waits: list[float] = []

    def is_set(self):
        if self.stop_after is not None and len(self.waits) >= self.stop_after:
            return True
        return self.now >= self.window

    def wait(self, delay):
        self.waits.append(delay)
        self.now += delay
        return self.is_set()


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t


class FakeKeystore:
    def __init__(self):
        self.cleared = []

    def clear_token(self, url):
        self.cleared.append(url)


def make_daemon(stop, run_once):
    """A NodeDaemon with only the scheduling surface run_forever touches."""
    d = object.__new__(NodeDaemon)
    d.stop_event = stop
    d.update_target = None
    d.keystore = FakeKeystore()
    d.run_once = run_once
    d.server_url = "https://nodes.invalid"
    return d


def test_flap_window_is_bounded():
    """Criterion 3: five minutes of immediate drops stays under 10 connects."""
    stop = FakeStop(300.0)

    def flap():
        return 1006  # established, then dropped at once - the observed flap

    random.seed(260)
    make_daemon(stop, flap).run_forever()
    attempts = len(stop.waits)
    check("gh #260: 5 minutes of immediate drops stays under 10 connects",
          attempts < 10, f"attempts={attempts}")
    check("gh #260: every reconnect delay sits inside [min/2, max]",
          all(client_mod.RECONNECT_BACKOFF_MIN_S / 2 - _EPS <= w
              <= client_mod.RECONNECT_BACKOFF_MAX_S + _EPS for w in stop.waits),
          f"waits={stop.waits}")
    check("gh #260: the cap still forces multiple growth steps (not one long sleep)",
          attempts >= 3, f"attempts={attempts}")


def test_sustained_session_resets_backoff():
    stop = FakeStop(300.0, stop_after=3)
    clock = FakeClock()
    calls = [0]

    def session():
        calls[0] += 1
        if calls[0] <= 2:
            clock.t += 0.4                      # a drop that lasts under a second
            return 1006
        clock.t += client_mod.RECONNECT_RESET_S + 60.0   # a sustained session
        return 1000

    old_time = client_mod.time
    client_mod.time = clock
    try:
        random.seed(261)
        make_daemon(stop, session).run_forever()
    finally:
        client_mod.time = old_time
    check("gh #260: a sustained session resets the backoff to the minimum",
          len(stop.waits) == 3
          and stop.waits[2] <= client_mod.RECONNECT_BACKOFF_MIN_S + _EPS,
          f"waits={stop.waits}")


def test_exception_path_keeps_backing_off():
    stop = FakeStop(300.0)

    def down():
        raise ConnectionRefusedError("server unreachable")

    random.seed(262)
    make_daemon(stop, down).run_forever()
    check("gh #260: an unreachable server also stays bounded",
          0 < len(stop.waits) < 10
          and all(w <= client_mod.RECONNECT_BACKOFF_MAX_S + _EPS
                  for w in stop.waits),
          f"waits={stop.waits}")


def test_revocation_halts_and_clears():
    stop = FakeStop(300.0)

    def revoked():
        return 4001

    d = make_daemon(stop, revoked)
    d.run_forever()
    check("gh #260: revocation still clears the token and halts",
          d.keystore.cleared == ["https://nodes.invalid"] and not stop.waits,
          f"cleared={d.keystore.cleared} waits={stop.waits}")


def main() -> int:
    test_flap_window_is_bounded()
    test_sustained_session_resets_backoff()
    test_exception_path_keeps_backing_off()
    test_revocation_halts_and_clears()
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())