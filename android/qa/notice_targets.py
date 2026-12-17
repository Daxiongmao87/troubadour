"""J13-E17: a tapped notification opens the place it is about.

Each case starts on a different view and on a page that is already loaded, so
landing on the app's first screen is not mistaken for following the notice. A
reply's exact chat and message are J13-E29 (reply_notice.py).
"""
from __future__ import annotations

import time

PROJECT = "Garden plan"
OTHER_PROJECT = "Kitchen plan"


def finished_project(store, uid: int, title: str) -> int:
    """A finished project, so no worker starts on it during the walk."""
    project = store.project_add(uid, title, "spec", time.time())
    pid = project["id"] if isinstance(project, dict) else int(project)
    store.project_set(pid, {"status": "done"})
    return pid


def cases(store, uid: int, chat: int) -> list[tuple[str, str, dict, str, str]]:
    """(name, start view, feed row, title, what the page must show).

    The project is an archived one. Projects lists every active project whatever
    was tapped, but opens the archive only for a link that names a project in
    it, so the row is on screen only if the notice's own project id arrived.
    """
    finished_project(store, uid, OTHER_PROJECT)
    project = finished_project(store, uid, PROJECT)
    if store.project_archive(uid, project) is None:
        raise RuntimeError("the project notice needs an archived project")
    approval = store.approvals_create(uid, chat, "shell", "exec", {"cmd": "ls"}, "list files")
    return [
        ("feed", "chat", {"kind": "post"}, "A post to open", "state.view === 'feed'"),
        ("approvals", "chat", {"kind": "needs_you", "important": True, "ref_id": approval},
         "Approval needed: list files",
         "state.view === 'approvals' && document.body.innerText.includes('list files')"),
        ("project", "chat", {"kind": "work_done"}, f"Project accepted: {PROJECT}",
         f"state.view === 'projects' && !!document.querySelector(\".list-item[data-id='{project}']\")"),
        ("chat", "feed", {"kind": "alert", "chat_id": chat}, "Something in this chat",
         f"state.view === 'chat' && state.chatId === {chat}"),
    ]


def tap_notice(h: dict, title: str) -> bool:
    h["adb"]("shell", "cmd", "statusbar", "expand-notifications")
    time.sleep(3)
    notice = next((n for n in h["ui"]().iter("node") if n.get("text") == title), None)
    if notice is not None:
        h["adb"]("shell", "input", "tap", *map(str, h["center"](notice)))
        time.sleep(5)
    return notice is not None


def run(h: dict, waiting: str) -> None:
    """``h`` holds the walk's helpers, as reply_notice.run takes them.

    ``waiting`` is the notice E16 left up. Android folds two notices of one app
    into a group, and a tap on a folded group opens the app and not a notice, so
    each case needs its notice to be the only one.
    """
    tap_notice(h, waiting)
    adb, store, uid = h["adb"], h["env"].store, h["uid"]
    landed = {}
    for name, start, row, title, want in cases(store, uid, h["env"].chat):
        adb("shell", "cmd", "statusbar", "collapse")
        h["launch"]()
        page = h["cdp"]()
        page.wait_for("typeof nav === 'function' && !!state.user", 40)
        # the page outlives a case, and the project case leaves the archive open
        page.evaluate(f"state.showArchivedProjects = false; nav('{start}')")
        ready = page.wait_for(f"state.view === '{start}' && !state.showArchivedProjects", 15)
        page.close()
        if not ready:
            landed[name] = f"never started on {start}"
            continue
        adb("shell", "input", "keyevent", "3")
        time.sleep(2)
        store.feed_add(uid, row.pop("kind"), title, "body", **row)
        h["run_job"]()
        if not tap_notice(h, title):
            landed[name] = "no notice to tap"
            continue
        page = h["cdp"]()
        arrived = page.wait_for(f"typeof state !== 'undefined' && {want}", 30)
        h["shot"](f"E17_{name}")
        landed[name] = "opened" if arrived else "on " + str(page.evaluate("state.view"))
        page.close()
    adb("shell", "cmd", "statusbar", "collapse")
    edge = h["edge"]
    edge("E17", set(landed.values()) == {"opened"}, f"tapped from another view: {landed}")
