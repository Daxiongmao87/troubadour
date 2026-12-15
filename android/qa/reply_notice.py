"""gh #70 on the phone: a plain reply notifies, and opens its own chat.

Lives apart from ``j13_check.py`` for a mechanical reason -- that harness is
within a line of the repository's 1,000-line ceiling -- and the split is along a
real seam: this is one journey segment (``J13-E28``/``J13-E29``) with one
subject, and everything it needs from the harness arrives explicitly in
``harness`` rather than through module globals it happens to can see.

Send through the real chat socket with a scripted text-only model. Check the
notification API before replaying the announcement so a missing engine write
cannot be hidden by the idempotence check.
"""

import json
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


def send_reply(env, uid, chat_id):
    from websockets.sync.client import connect

    env.store.settings_put(uid, {"proactive": "off"})
    env.reset_llm()
    with env.session() as session:
        url = env.base + "/api/notifications"
        cursor = session.get(url, params={"since": 0}, timeout=10).json()["now"]

        def notices():
            result = session.get(url, params={"since": cursor}, timeout=10)
            result.raise_for_status()
            return [item for item in result.json()["items"]
                    if item.get("chat_id") == chat_id and item["title"] == REPLY_TITLE]

        headers = {"Cookie": "tb_session=" + session.cookies["tb_session"]}
        with connect(f"ws://127.0.0.1:{env.port}/ws/chat/{chat_id}",
                     additional_headers=headers) as ws:
            ws.send(json.dumps({"type": "user_message", "text": "What is the capital of Peru?"}))
            # Use the same wait as the WebView destination check.
            deadline = time.monotonic() + 30
            while not (items := notices()):
                if time.monotonic() >= deadline:
                    raise AssertionError("the engine did not publish a reply notice")
                time.sleep(0.5)
        events = env.store.events_after(chat_id, 0)
        final = [event for event in events if event["type"] == "assistant_message"][-1]
        assert final["payload"]["text"] == "Lima."
        assert len(items) == 1 and items[0]["category"] == "chat_reply"
        assert items[0]["target"] == f"chat/{chat_id}/{final['id']}"
        assert items[0]["body"] == "Open Troubadour to read your reply."
        from server.reply_surface import surface_reply
        surface_reply(env.store, uid, chat_id)
        assert notices() == items, "a second announcement changed the notice"
        return final["seq"]


def run(harness) -> None:
    """Walk J13-E28 (the notice arrives, once) and J13-E29 (it opens its chat).

    ``harness`` supplies the device and fixture helpers this segment calls:
    ``env``, ``uid``, ``edge``, ``shot``, ``ui``, ``center``, ``cdp``,
    ``run_job``, ``notif_titles``, ``adb``.
    """
    env, uid, edge = harness["env"], harness["uid"], harness["edge"]
    chat = env.store.chat_create(uid, "Reply on the phone")
    harness["adb"]("shell", "input", "keyevent", "3")
    time.sleep(2)
    seq = send_reply(env, uid, chat["id"])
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
        f" && state.chatId === {chat['id']}"
        f" && document.activeElement.dataset.eventSeq === '{seq}'"
        " && document.activeElement.textContent.includes('Lima.')", 30)
    harness["shot"]("E29_reply_opened_chat")
    edge("E29", bool(landed),
         f"tapped the reply notice; chat={chat['id']} reply={seq} focused={bool(landed)}")
    page.close()
    harness["adb"]("shell", "cmd", "statusbar", "collapse")
