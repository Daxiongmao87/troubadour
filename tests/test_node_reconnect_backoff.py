"""#260: a node whose connection keeps dropping backs off; it does not
reconnect about once per second.

On `origin/main` 1bcc8dc the node's reconnect loop reset its backoff to 1 s
whenever run_once() returned without an exception - including a connection
that was established and dropped at once. A flapping link therefore produced
a connect roughly every second: a self-hosted instance's node audit recorded
10,046 node.connect events in 4h (median gap 1.0 s) against a normal rate
under 25/day, with 28 failed node operations racing the same window. The
defect evidence is that measurement, not this suite's red on 1bcc8dc: the
suite exits 1 there by AttributeError on the new RECONNECT_* constants
before any behavioural assertion runs - the red is structural, as recorded
in the PR body's red_before_green. The suite pins what replaces the
behaviour:

1. five minutes of immediate drops yields a bounded connect count (<= 10
   for every seed - the worst case measured exactly 10 over 5000 seeds -
   against the observed ~300), with every delay inside [min/2, max];
2. only a sustained session (>= RECONNECT_RESET_S) counts as healthy again
   and resets the backoff - an immediate drop keeps it growing;
3. the exception path (server unreachable) keeps the pre-#260 30 s cap, and
   recovery after an outage of 1 min, 10 min or 2 h is within that bound
   (criterion 4: no regression to normal reconnect behaviour);
4. credential revocation (4001) still clears the token and halts;
5. the delay carries equal jitter, so a flapping fleet does not reconnect
   in lockstep - checked directly on _reconnect_delay, so the other checks
   cannot pass with no jitter at all.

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

    def __init__(self, window_s, stop_after=None, clock=None):
        self.window = window_s
        self.stop_after = stop_after
        self.clock = clock  # when set, every wait advances it too (one timeline)
        self.now = 0.0
        self.waits: list[float] = []

    def is_set(self):
        if self.stop_after is not None and len(self.waits) >= self.stop_after:
            return True
        return self.now >= self.window

    def wait(self, delay):
        self.waits.append(delay)
        self.now += delay
        if self.clock is not None:
            self.clock.t += delay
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
    """Criterion 3: five minutes of immediate drops stays at <= 10 connects
    for every seed. A single seed is not enough: with real jitter the worst
    case reaches exactly 10 (measured over 5000 seeds), so the bound is
    stated as <= 10 and checked across 50 seeds here."""

    def flap():
        return 1006  # established, then dropped at once - the observed flap

    counts = []
    for seed in range(260, 310):
        stop = FakeStop(300.0)
        random.seed(seed)
        make_daemon(stop, flap).run_forever()
        counts.append(len(stop.waits))
    check("gh #666: 5 minutes of immediate drops stays at <= 10 connects for all 50 seeds",
          max(counts) <= 10,
          f"max={max(counts)} mean={sum(counts) / len(counts):.1f} counts={counts}")
    stop = FakeStop(300.0)
    random.seed(260)
    make_daemon(stop, flap).run_forever()
    check("gh #666: every reconnect delay sits inside [min/2, max]",
          all(client_mod.RECONNECT_BACKOFF_MIN_S / 2 - _EPS <= w
              <= client_mod.RECONNECT_BACKOFF_MAX_S + _EPS for w in stop.waits),
          f"waits={stop.waits}")
    check("gh #666: the cap still forces multiple growth steps (not one long sleep)",
          min(counts) >= 3, f"counts={counts}")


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
    check("gh #666: a sustained session resets the backoff to the minimum",
          len(stop.waits) == 3
          and stop.waits[2] <= client_mod.RECONNECT_BACKOFF_MIN_S + _EPS,
          f"waits={stop.waits}")


def test_exception_path_keeps_backing_off():
    stop = FakeStop(300.0)

    def down():
        raise ConnectionRefusedError("server unreachable")

    random.seed(262)
    make_daemon(stop, down).run_forever()
    # The count bound is the pacing bound, not the flap bound: at the old 30 s
    # cap a 5-minute window holds ~17 waits (worst case ~23 at minimum jitter)
    # - the pre-#260 behaviour, and far from the ~300 of the 1/s loop.
    check("gh #666: an unreachable server keeps the old 30 s outage cap - every wait inside [min/2, 30 s], bounded pacing",
          3 <= len(stop.waits) < 25
          and all(client_mod.RECONNECT_BACKOFF_MIN_S / 2 - _EPS <= w
                  <= client_mod.RECONNECT_OUTAGE_MAX_S + _EPS
                  for w in stop.waits),
          f"waits={stop.waits}")


def test_outage_recovery_within_old_bound():
    """Criterion 4: after a sustained session and an outage of any length,
    the node is back within the pre-#260 bound once the server answers -
    the time from server-back to the next successful connect never exceeds
    the outage cap, and no wait during the outage exceeds it either."""
    for outage_s in (60.0, 600.0, 7200.0):
        stop = FakeStop(1000000.0)
        clock = FakeClock()
        stop.clock = clock
        state = {"phase": "healthy", "server_back": 0.0, "recovery": None}
        old_time = client_mod.time
        client_mod.time = clock
        try:
            random.seed(int(263 + outage_s))

            def run_once():
                if state["phase"] == "healthy":
                    # one sustained session, then the outage starts
                    clock.t += client_mod.RECONNECT_RESET_S + 60.0
                    state["phase"] = "outage"
                    state["server_back"] = clock.t + outage_s
                    return 1000
                if clock.t < state["server_back"]:
                    raise ConnectionRefusedError("server unreachable")
                # the server answers again: this attempt reconnects
                state["recovery"] = clock.t - state["server_back"]
                stop.window = stop.now  # let the loop end after this attempt
                return 1000

            make_daemon(stop, run_once).run_forever()
        finally:
            client_mod.time = old_time
        cap = client_mod.RECONNECT_OUTAGE_MAX_S
        check(f"gh #666: recovery after a {outage_s / 60:.0f} min outage is within the old {cap:.0f} s bound",
              state["recovery"] is not None and state["recovery"] <= cap + _EPS,
              f"recovery={state['recovery']}")
        check(f"gh #666: every wait around the {outage_s / 60:.0f} min outage is <= the outage cap",
              all(w <= cap + _EPS for w in stop.waits),
              f"max_wait={max(stop.waits)}")


def test_delay_carries_jitter():
    """Docstring item 5: the delay carries equal jitter - inside [b/2, b]
    and varying across draws, so a flapping fleet does not reconnect in
    lockstep. Without this check every other assertion would also pass
    with no jitter at all."""
    d = make_daemon(FakeStop(0.0), lambda: 1000)
    random.seed(264)
    b = client_mod.RECONNECT_BACKOFF_MIN_S * 8.0  # 16 s, mid-growth
    draws = [d._reconnect_delay(b) for _ in range(200)]
    check("gh #666: the delay carries equal jitter inside [b/2, b] and varies across draws",
          all(b / 2 - _EPS <= x <= b + _EPS for x in draws)
          and len(set(draws)) > 10
          and max(draws) - min(draws) > b / 4,
          f"min={min(draws):.2f} max={max(draws):.2f} distinct={len(set(draws))}")


def test_revocation_halts_and_clears():
    stop = FakeStop(300.0)

    def revoked():
        return 4001

    d = make_daemon(stop, revoked)
    d.run_forever()
    check("gh #666: revocation still clears the token and halts",
          d.keystore.cleared == ["https://nodes.invalid"] and not stop.waits,
          f"cleared={d.keystore.cleared} waits={stop.waits}")


def main() -> int:
    test_flap_window_is_bounded()
    test_sustained_session_resets_backoff()
    test_exception_path_keeps_backing_off()
    test_outage_recovery_within_old_bound()
    test_delay_carries_jitter()
    test_revocation_halts_and_clears()
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())