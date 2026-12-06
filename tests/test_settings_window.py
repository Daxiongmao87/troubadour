"""gh #58 regression: the window-override chain and the calibration
store, pinned at the layer where each lives.

The chain is the whole feature's foundation -- the owner's gateway
publishes a window for 2 models out of 24, so discovery can never be
the only source, and a Settings override must beat it, and the host
env must sit between them. The calibration map is the second: it is
what turns "the endpoint lied about size" into a self-correcting
ratio instead of a permanent guess.

Pins:
  1. the three new settings columns migrate onto an old row and the
     fresh Store opens twice without error;
  2. context_window round-trips; "" and "128000" normalize to int;
     bool/negative/float/junk are StoreErrors; unrelated saves never
     clobber it;
  3. token_ratio and context_window_detected have dedicated writers:
     a generic settings_put cannot move them;
  4. settings_record_ratio: first sample stands alone, repeats
     converge, extremes clamp, models keep separate keys;
  5. Engine._resolve_window: account > env > discovery > default, and
     a discovery hit is written through to context_window_detected
     while a miss clears it;
  6. settings_get keeps the three columns visible to the API layer.

Script-style: PASS/FAIL per check, exit non-zero on any FAIL.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client  # noqa: E402
from server import config, engine as engine_mod  # noqa: E402
from server.db import Store, StoreError  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


tmp = Path(tempfile.mkdtemp(prefix="tb58w-"))
db = tmp / "t.db"
store = Store(str(db))
uid = store.create_user("w@x.io", "pass-123")
uid2 = store.create_user("w2@x.io", "pass-123")

# 1. migration + reopen.
s = store.settings_get(uid)
check("1a fresh settings expose the three columns",
      {"context_window", "context_window_detected", "token_ratio"}
      <= set(s) and s["context_window"] == 0
      and s["context_window_detected"] == 0 and s["token_ratio"] == "{}",
      f"cw={s.get('context_window')} det={s.get('context_window_detected')}")
store.settings_put(uid, {"model": "m", "context_window": 4096})
Store(str(db))  # a second open must not choke on the migrated schema
s = Store(str(db)).settings_get(uid)
check("1b reopened store keeps migrated rows",
      s["context_window"] == 4096, f"cw={s['context_window']}")

# 2. context_window validation and normalization.
store.settings_put(uid, {"context_window": 262144})
check("2a context_window round-trips",
      store.settings_get(uid)["context_window"] == 262144)
store.settings_put(uid, {"context_window": ""})
check("2b blank means auto (0)",
      store.settings_get(uid)["context_window"] == 0)
store.settings_put(uid, {"context_window": "128000"})
check("2c a numeric string normalizes to int",
      store.settings_get(uid)["context_window"] == 128000)
bad = 0
for junk in (-5, True, 1.5, "wide"):
    try:
        store.settings_put(uid, {"context_window": junk})
    except StoreError:
        bad += 1
check("2d negative/bool/float/junk are StoreErrors", bad == 4,
      f"rejected={bad}/4")
store.settings_put(uid, {"context_window": 32000})
store.settings_put(uid, {"policy": "cautious"})
check("2e an unrelated save keeps the window",
      store.settings_get(uid)["context_window"] == 32000)

# 3. dedicated writers only.
store.settings_record_ratio(uid, "m", 3.0)
store.settings_set_window_detected(uid, 262144)
store.settings_put(uid, {"token_ratio": "{}",
                         "context_window_detected": 1,
                         "model": "m"})
after = store.settings_get(uid)
check("3a generic settings_put cannot clobber the ratio map",
      "3" in after["token_ratio"], f"ratio={after['token_ratio']}")
check("3b generic settings_put cannot clobber the detected window",
      after["context_window_detected"] == 262144,
      f"det={after['context_window_detected']}")

# 4. the calibration EMA.
check("4a the first sample stands alone",
      store.settings_record_ratio(uid2, "a", 2.4) == 2.4)
r = 2.4
for _ in range(15):
    r = store.settings_record_ratio(uid2, "a", 3.2)
check("4b repeats converge on the measured value",
      abs(r - 3.2) < 0.05, f"r={r:.3f}")
hi = 3.2
for _ in range(40):
    hi = store.settings_record_ratio(uid2, "a", 99.0)
check("4c a junk-high sample clamps at 8.0", abs(hi - 8.0) < 0.01,
      f"hi={hi:.3f}")
lo = 8.0
for _ in range(40):
    lo = store.settings_record_ratio(uid2, "a", 0.01)
check("4d a junk-low sample clamps at 1.5", abs(lo - 1.5) < 0.01,
      f"lo={lo:.3f}")
store.settings_record_ratio(uid2, "b", 5.0)
check("4e models keep separate ratio keys",
      store.settings_token_ratio(uid2) == {"a": lo, "b": 5.0},
      f"map={store.settings_token_ratio(uid2)}")
check("4f the map survives a reopen",
      Store(str(db)).settings_token_ratio(uid2).get("b") == 5.0)

# 5. Engine._resolve_window: account > env > discovery > default.
eng = engine_mod.Engine(store, None, None)
orig_disc = client.discover_capabilities
orig_env = config.CONTEXT_WINDOW
try:
    store.settings_put(uid, {"context_window": 131072})
    got = eng._resolve_window(uid, {"context_window": 131072,
                                    "context_window_detected": 0})
    check("5a the account override wins",
          got == (131072, "account"), f"got={got}")
    client.discover_capabilities = lambda cfg, timeout=5: {"context_window": 200000}
    config.CONTEXT_WINDOW = 65536
    got = eng._resolve_window(uid, {"context_window": 0})
    check("5b host env beats discovery",
          got == (65536, "env"), f"got={got}")
    config.CONTEXT_WINDOW = 0
    got = eng._resolve_window(uid, {"context_window": 0,
                                    "context_window_detected": 0})
    det = store.settings_get(uid)["context_window_detected"]
    check("5c discovery fills an unset chain and is written through",
          got == (200000, "discovered") and det == 200000,
          f"got={got} detected={det}")
    client.discover_capabilities = lambda cfg, timeout=5: {"context_window": None, "max_output_tokens": None}
    got = eng._resolve_window(uid, {"context_window": 0,
                                    "context_window_detected": 200000})
    det = store.settings_get(uid)["context_window_detected"]
    check("5d undiscoverable falls to the default and clears the cache",
          got == (config.CONTEXT_WINDOW_DEFAULT, "default") and det == 0,
          f"got={got} detected={det}")
    client.discover_capabilities = lambda cfg, timeout=5: (_ for _ in ()).throw(
        RuntimeError("probe exploded"))
    try:
        got = eng._resolve_window(uid, {"context_window": 0})
        ok5e = got == (config.CONTEXT_WINDOW_DEFAULT, "default")
    except Exception as exc:  # noqa: BLE001
        ok5e = False
        got = repr(exc)
    check("5e a raising probe still resolves the default", ok5e,
          f"got={got}")
finally:
    client.discover_capabilities = orig_disc
    config.CONTEXT_WINDOW = orig_env

fails = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}"
      + (f" -> {fails}" if fails else ""))
sys.exit(1 if fails else 0)
