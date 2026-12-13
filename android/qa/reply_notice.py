"""gh #70 on the phone: a plain reply notifies, and opens its own chat.

Lives apart from ``j13_check.py`` for a mechanical reason -- that harness is
within a line of the repository's 1,000-line ceiling -- and the split is along a
real seam: this is one journey segment (``J13-E28``/``J13-E29``) with one
subject, and everything it needs from the harness arrives explicitly in
``harness`` rather than through module globals it happens to can see.

Why the notice is written through the production seam and not by the model:
gh #70's whole claim is that a reply needs **no tool call and no proactive
dial** to notify. Driving a turn through the scripted LLM would exercise the
engine's turn machinery, which this segment is not about, and would tempt a
reader into thinking a tool call is part of the path. So the rows are appended
as the engine would have written them and then handed to
``server.reply_surface.surface_reply`` -- the same function a finished turn
calls -- against the same database the server is serving. E16 does exactly this
with ``env.store.feed_add``.

The turn is announced **twice** on purpose. That is the retry/reconnect case:
idempotence is the property under test, and it is only visible if a second
announcement of the same turn does not produce a second notification.
"""

import re
import time

REPLY_TITLE = "Reply ready"

#: Android's title line as ``dumpsys notification --noredact`` prints it.
_TITLE_RE = re.compile(r"android\.title=String \(([^)]*)\)")


def notif_titles(adb) -> list[str]:
    """Every notification title the device currently holds.

    Shared with the pre-existing J13-E16 check, which is why it lives here
    rather than beside the gh #70 segment below.
    """
    return _TITLE_RE.findall(adb("shell", "dumpsys", "notification", "--noredact"))


def run_job(adb, pkg: str, wait_s: int = 8) -> str:
    """Run the notification job now; return what it logged (TBNotify).

    ``wait_s`` is not a tuning knob for a slow assertion, it is how long the
    job needs to wake, poll the server and post: the schedule is the 15-minute
    periodic check, forced here so the journey does not literally wait 15
    minutes. What it does NOT claim is low latency -- the issue is explicit
    that Android may defer the periodic job, so this edge proves delivery, not
    promptness.
    """
    adb("logcat", "-c")
    adb("shell", "cmd", "jobscheduler", "run", "-f", pkg, "4201")
    time.sleep(wait_s)
    log = adb("logcat", "-d", "-s", "TBNotify:I")
    print("   job:", " | ".join(
        ln.split("TBNotify:")[-1].strip() for ln in log.splitlines()[-4:]),
        flush=True)
    return log


def run(harness) -> None:
    """Walk J13-E28 (the notice arrives, once) and J13-E29 (it opens its chat).

    ``harness`` supplies the device and fixture helpers this segment calls:
    ``env``, ``uid``, ``edge``, ``shot``, ``ui``, ``center``, ``cdp``,
    ``run_job``, ``notif_titles``, ``adb``.
    """
    env, uid, edge = harness["env"], harness["uid"], harness["edge"]
    chat = env.store.chat_create(uid, "Reply on the phone")
    env.store.events_append(chat["id"], "user_message",
                            {"text": "what is the capital of Peru?"})
    env.store.events_append(chat["id"], "assistant_message",
                            {"text": "Lima."})
    from server.reply_surface import surface_reply
    row = surface_reply(env.store, uid, chat["id"])
    surface_reply(env.store, uid, chat["id"])   # the same turn, announced twice
    if row is None:
        edge("E28", False, "surface_reply wrote no notice row")
        edge("E29", False, "no notice to tap")
        return
    harness["adb"]("shell", "input", "keyevent", "3")     # app to background
    time.sleep(2)
    run_job(harness["adb"], harness["pkg"])
    titles = notif_titles(harness["adb"])
    dump = harness["adb"]("shell", "dumpsys", "notification", "--noredact")
    private = "Open Troubadour to read your reply." in dump and "Lima." not in dump
    edge("E28", titles.count(REPLY_TITLE) == 1 and private, f"private={private} titles={titles}")
    harness["adb"]("shell", "cmd", "statusbar", "expand-notifications")
    time.sleep(2)
    harness["shot"]("E28_reply_notification")
    target = next((n for n in harness["ui"]().iter("node")
                   if n.get("text") == REPLY_TITLE), None)
    if target is None:
        edge("E29", False, "the reply notice was not on screen to tap")
        harness["adb"]("shell", "cmd", "statusbar", "collapse")
        return
    harness["adb"]("shell", "input", "tap", *map(str, harness["center"](target)))
    time.sleep(5)
    page = harness["cdp"]()
    # the deep link is chat/<id>/<event id>: the app must land on THIS chat
    landed = page.wait_for(
        "typeof state !== 'undefined' && state.view === 'chat'"
        f" && state.chatId === {chat['id']}", 30)
    harness["shot"]("E29_reply_opened_chat")
    edge("E29", bool(landed),
         f"tapped the reply notice; chat={chat['id']} on chat view={bool(landed)}")
    page.close()
    harness["adb"]("shell", "cmd", "statusbar", "collapse")
