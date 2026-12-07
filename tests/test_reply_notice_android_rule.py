"""Android's own foreground rule, measured against the requirement (gh #70).

The issue's wording is "Suppress intrusive alerts only when the specific reply
has actually been viewed", and its acceptance line says "different foreground
chat ... receive appropriate alert". ``Notify.java`` does not implement that: it
drops the *entire* batch when the app is in the foreground, regardless of which
chat is open. So a phone sitting open on chat A does not alert for a reply that
landed in chat B. That is a real gap, and it belongs to the Android app, not to
the server -- which is why it is written down here rather than quietly "fixed"
by a heuristic.

Deciding it per-chat on the phone would need the WebView to tell native code
which chat is open. The app already reads the page URL
(``MainActivity.currentPageUrl``, volatile, updated in
``WebViewClient.onPageStarted``), but the SPA changes chat without a page load,
so a reliable per-chat foreground signal is a new bridge, not a one-line change.
The cheap alternative -- suppress only when the URL matches -- would silently
suppress nothing at all, because the URL does not track in-app navigation.
Shipping that as a fix would be worse than recording the gap.

This test therefore pins what the code promises TODAY, so a later change to that
rule is a decision and not a surprise. It greps the shipped Java: no JDK or
Gradle exists in this sandbox (measured: ``javac`` and ``gradle`` are absent and
there is no Android SDK), so behaviour on a real device is NOT verified here --
``tests/test_reply_notifications.py`` covers the server half, and J13-E28/E29
cover the device half in CI.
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

    # 1. the batch-wide foreground suppression, quoted exactly
    fg = re.search(r"if \(items\.length\(\) == 0 \|\| MainActivity\.foreground\)\s*return;",
                   src)
    check("Android drops the whole batch when the app is in the foreground",
          fg is not None, str(fg.group(0))[:120] if fg else "pattern gone")
    check("that suppression is NOT per chat: no open-chat comparison exists",
          "foreground" in src and not re.search(
              r"foreground.*chat|chat.*foreground", src, re.I),
          "gap #70-a, see this module's docstring")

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
    check("native code has NO per-chat signal (why the gap is not a one-liner)",
          "currentPageUrl" in act
          and not re.search(r"static.*currentChat|openChatId", act),
          "would need a new JS bridge")

    fails = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    for n in fails:
        print(f"  FAIL {n}")
    return len(fails)


if __name__ == "__main__":
    sys.exit(main())
