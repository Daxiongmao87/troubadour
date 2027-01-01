"""Native wiring for the per-reply server read test (#146, #147).

The API filters specific read events. The Android client can still suppress
ordinary Feed alerts while in front. A reply to another chat stays eligible.
See test_reply_notifications.py for the API and J13-E28/E29 on the emulator.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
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

    check("the live foreground flag reaches the dispatch rule",
          "NotificationPoll.dispatch(cat, target, MainActivity.foreground," in src)
    if shutil.which("javac") and shutil.which("java"):
        with tempfile.TemporaryDirectory() as classes:
            subprocess.run(["javac", "-d", classes, NOTIFY.with_name("NotificationPoll.java"),
                            ROOT / "android/qa/NotificationPollTest.java"], check=True)
            subprocess.run(["java", "-cp", classes, "org.troubadour.app.NotificationPollTest"],
                           check=True)
    else:
        print("SKIP native dispatch and cancellation checks require a JDK")
    check("commit cursor only after delivery",
          src.index("deliver(c, p, d)") < src.index("putLong(SINCE")
          and ".putLong(AFTER_ID, nextId)" in src)
    check("reply body from server and stable retry alerts",
          'it.optString("body", "")' in src and ".setOnlyAlertOnce(true)" in src)
    check("reply and mark-as-read actions",
          "NotifyActionReceiver.ACTION_REPLY" in src
          and "NotifyActionReceiver.ACTION_MARK_READ" in src
          and "addRemoteInput" in src)
    check("64-bit row tags and intent URIs avoid int overflow",
          "NotificationPoll.rowTag(rowId)" in src
          and "NotificationPoll.rowIntentUri(rowId)" in src
          and "100 + it.getInt" not in src)
    check("large ordinary batches post every item via deliverOrdinary with group summary",
          "NotificationPoll.deliverOrdinary(" in src
          and "builder.setGroupSummary(true)" in src)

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
