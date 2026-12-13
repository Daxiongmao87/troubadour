"""Native wiring for the per-reply server read test (#146, #147).

The API filters specific read events. The Android client can still suppress
ordinary Feed alerts while in front. A reply to another chat stays eligible.
See test_reply_notifications.py for the API and J13-E28/E29 on the emulator.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

NOTIFY = ROOT / "android" / "app" / "src" / "main" / "java" / "org" / "troubadour" / "app" / "Notify.java"
ACTIVITY = ROOT / "android" / "app" / "src" / "main" / "java" / "org" / "troubadour" / "app" / "MainActivity.java"

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def main() -> int:
    src = NOTIFY.read_text(encoding="utf-8")

    check("direct replies are handled separately from foreground Feed suppression",
          'if ("chat_reply".equals(cat) && target.matches("chat/[0-9]+/[0-9]+"))' in src
          and 'else if (!MainActivity.foreground)' in src
          and '|| MainActivity.foreground' not in src)
    check("commit cursor only after delivery",
          src.index("deliver(c, p, d)") < src.index("putLong(SINCE")
          and ".putLong(AFTER_ID, nextId)" in src)
    check("private body and stable retry alerts",
          "R.string.reply_body" in src and ".setOnlyAlertOnce(true)" in src)

    # 2. the per-turn dedup key gh #70 depends on
    key = re.search(r'String key = cat \+ "\\0" \+ it\.optString\("title", ""\)'
                    r' \+ "\\0" \+ target;', src)
    check("the poll batch dedups on (category, title, target)",
          key is not None, str(key.group(0))[:120] if key else "key changed")
    check("so a per-turn target is what keeps two replies apart (#70)",
          'it.optString("target", "")' in src, "target is read first")

    # 3. the channel the notice rides on
    check("direct chat replies have their own native channel",
          'CH_CHAT_REPLY = "tb_chat_reply"' in src, "channel id")

    # 4. the app's own foreground flag, and what native code knows about the page
    act = ACTIVITY.read_text(encoding="utf-8")
    check("MainActivity owns the foreground flag the rule reads",
          "static volatile boolean foreground" in act
          and "foreground = false" in act, "onPause")
    fails = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    for n in fails:
        print(f"  FAIL {n}")
    return len(fails)


if __name__ == "__main__":
    sys.exit(main())
