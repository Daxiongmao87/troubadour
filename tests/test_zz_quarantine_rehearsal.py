"""Synthetic flaky suite for the hosted quarantine-issue rehearsal (#528/#507).

Temporary fixture (expired-refusal step): removed after the hosted rehearsal on main. Attempt 1 fails
on purpose so the runner retries and records the suite as flaky; attempt 2
passes so CI stays green.
"""
import os

attempt = int(os.environ.get("JOURNEY_ATTEMPT", "1"))
if attempt < 2:
    print("FAIL quarantine rehearsal flake: attempt 1 fails on purpose")
    raise SystemExit(1)
print("PASS quarantine rehearsal flake: passes on retry (updated fixture)")
