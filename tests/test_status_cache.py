"""Regression tests for gh #20 (sandbox manager): status() must TTL-cache
the docker inspect result, invalidated by lifecycle actions.

Script-style: plain checks, PASS/FAIL per check, exit non-zero on fail.
subprocess.run is monkeypatched — no docker daemon needed. Pinned:
two status() calls within the TTL trigger one subprocess; after stop()
the next status() shells out again (stale cache would report running).
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["SANDBOX_STATUS_TTL_S"] = "60"

from sandboxctl import manager as mgr  # noqa: E402
RESULTS: list[tuple[str, bool]] = []
CALLS: list[list[str]] = []
STATE = {"running": "running"}


def check(name, ok, detail=""):
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")
CALLS: list[list[str]] = []
STATE = {"running": "running"}


class FakeProc:
    returncode = 0
    stderr = ""

    @property
    def stdout(self):
        return STATE["running"] + "\n"


def fake_run(args, **kw):
    CALLS.append(list(args))
    return FakeProc()


mgr.subprocess.run = fake_run

# gh #40: construction now shells one docker ps (adoption of running
# containers into the persisted idle clock). The pin below is about
# status() alone, so start the count after construction.
m = mgr.SandboxManager(root=tempfile.mkdtemp(), idle_s=36000)
CALLS.clear()
m.status(7)
m.status(7)
check("ttl_cache_single_spawn", len(CALLS) == 1, f"calls={len(CALLS)}")

CALLS.clear()
STATE["running"] = "stopped"
m.status(7)
check("cache_hides_change_within_ttl", len(CALLS) == 0, f"calls={len(CALLS)}")


def fake_run2(args, **kw):
    CALLS.append(list(args))
    p = FakeProc()
    return p


mgr.subprocess.run = fake_run2
STATE["running"] = "running"
m.stop(7)
n_before = len(CALLS)
m.status(7)
check("stop_invalidates_cache", len(CALLS) > n_before,
      f"calls after stop={len(CALLS) - n_before}")

fails = sum(1 for _, ok in RESULTS if not ok)
print(f"TOTAL {len(RESULTS)} FAIL {fails}")
sys.exit(1 if fails else 0)
