"""Tool registry: OpenAI function schemas, classes, and execution.

Paths default under /home/guest/workspace inside the sandbox (volume-
backed, host-visible). fs/shell run via sandbox.run(); browser tools
reuse one CdpPage per user so snapshot uids stay valid.
"""
import base64
import re
import shlex
import threading
import time

from . import skills as skills_mod

WS = "/home/guest/workspace"
_READONLY_FIRST = {"ls", "cat", "grep", "head", "tail", "wc", "find",
                   "pwd", "whoami", "git", "du", "df", "file"}
_pages: dict[int, object] = {}
_pages_lock = threading.Lock()
_sem: threading.Semaphore | None = None
_sem_lock = threading.Lock()


def _fn(name, desc, props=None, required=None):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props or {},
                       "required": required or []}}}


_P = {"type": "string"}
TOOL_SCHEMAS = [
    _fn("fs.list", "List files at path (default workspace root).",
        {"path": _P}),
    _fn("fs.read", "Read a text file.", {"path": _P}, ["path"]),
    _fn("fs.write", "Write content to a file (creates dirs).",
        {"path": _P, "content": _P}, ["path", "content"]),
    _fn("shell", "Run a shell command in the sandbox.", {"cmd": _P},
        ["cmd"]),
    _fn("shell.readonly", "Run an allowlisted read-only command.",
        {"cmd": _P}, ["cmd"]),
    _fn("browser.open", "Navigate the sandbox browser to a URL.",
        {"url": _P}, ["url"]),
    _fn("browser.snapshot", "Accessibility snapshot with clickable uids."),
    _fn("browser.click", "Click element by uid from snapshot.",
        {"uid": _P}, ["uid"]),
    _fn("browser.type", "Type text into element by uid.",
        {"uid": _P, "text": _P}, ["uid", "text"]),
    _fn("browser.scroll", "Scroll page by dy pixels.",
        {"dy": {"type": "integer"}}),
    _fn("browser.back", "Navigate back."),
    _fn("browser.newtab", "Open a new browser tab at url.", {"url": _P}),
    _fn("browser.submit", "Press Return in the focused element."),
    _fn("browser.screenshot", "Screenshot the browser page."),
    _fn("desktop.screenshot", "Screenshot the whole virtual desktop."),
    _fn("goal.add", "Track a goal or tracking item.",
        {"title": _P, "subtitle": _P,
         "section": {"type": "string", "enum": ["goal", "tracking"]}},
        ["title"]),
    _fn("idea.add", "Save an idea.", {"title": _P, "body": _P},
        ["title"]),
    _fn("cron.add", "Schedule a recurring prompt: seconds or HH:MM.",
        {"prompt": _P, "cron": _P}, ["prompt", "cron"]),
    _fn("memory.write", "Append a durable note to MEMORY.md.",
        {"text": _P}, ["text"]),
    _fn("artifact.save", "Save a kept artifact file.",
        {"title": _P, "kind": _P, "content": _P},
        ["title", "kind", "content"]),
    _fn("read_skill", "Load a skill's body by id.", {"skill_id": _P},
        ["skill_id"]),
    _fn("subagent.spawn", "Run a subtask in a side chat (depth 1).",
        {"task": _P}, ["task"]),
]

TOOL_CLASS = {
    "fs.list": "read", "fs.read": "read", "shell.readonly": "read",
    "browser.snapshot": "read", "browser.screenshot": "read",
    "desktop.screenshot": "read", "read_skill": "read",
    "shell": "write", "fs.write": "write", "browser.open": "write",
    "browser.click": "write", "browser.type": "write",
    "browser.scroll": "write", "browser.back": "write",
    "browser.newtab": "write", "goal.add": "write", "idea.add": "write",
    "cron.add": "write", "memory.write": "write", "artifact.save": "write",
    "subagent.spawn": "write", "browser.submit": "sensitive-write",
}


def _path(p):
    p = p or "."
    if not p.startswith("/"):
        p = f"{WS}/{p.lstrip('./')}"
    return p


def _out(res):
    text = (res.get("out") or "") + (res.get("err") or "")
    return res.get("rc") == 0, text[:6000]


def _page(user_id, sandbox):
    with _pages_lock:
        page = _pages.get(user_id)
        if page is None:
            page = sandbox.cdp_page(user_id)
            _pages[user_id] = page
        return page


def _drop_page(user_id):
    with _pages_lock:
        _pages.pop(user_id, None)


def _write_b64(sandbox, user_id, path, data: bytes):
    b64 = base64.b64encode(data).decode()
    q = shlex.quote(path)
    res = sandbox.run(user_id, f"mkdir -p $(dirname {q}) && "
                               f"printf %s {shlex.quote(b64)} | "
                               f"base64 -d > {q}")
    return _out(res)


def _screenshot_to_file(sandbox, user_id, png: bytes, prefix):
    name = f"{prefix}-{int(time.time())}.png"
    return _write_b64(sandbox, user_id, f"{WS}/screenshots/{name}", png)


def execute(user_id, name, args, store, sandbox, cfg, chat_id):
    """Run one tool; returns (ok, output-text)."""
    try:
        return _execute(user_id, name, args, store, sandbox, cfg, chat_id)
    except Exception as exc:  # noqa: BLE001 - tool errors are data
        return False, f"tool error: {exc!r}"[:500]


def _execute(user_id, name, args, store, sandbox, cfg, chat_id):
    a = args or {}
    if name == "shell":
        return _out(sandbox.run(user_id, a["cmd"]))
    if name == "shell.readonly":
        cmd = a["cmd"].strip()
        first = cmd.split()[0] if cmd.split() else ""
        if first not in _READONLY_FIRST or re.search(r"[;|&`$(]", cmd):
            return False, f"not allowlisted: {first}"
        return _out(sandbox.run(user_id, cmd))
    if name == "fs.list":
        return _out(sandbox.run(user_id, f"ls -la {shlex.quote(_path(a.get('path')))}"))
    if name == "fs.read":
        return _out(sandbox.run(user_id, f"cat {shlex.quote(_path(a['path']))}"))
    if name == "fs.write":
        return _write_b64(sandbox, user_id, _path(a["path"]),
                          (a.get("content") or "").encode())
    if name == "artifact.save":
        slug = re.sub(r"[^a-z0-9]+", "-", a["title"].lower()).strip("-")
        kind = re.sub(r"[^a-z0-9]+", "", a["kind"].lower())[:8] or "txt"
        rel = f"workspace/artifacts/{slug}.{kind}"
        ok, out = _write_b64(sandbox, user_id, f"/home/guest/{rel}",
                             (a.get("content") or "").encode())
        if not ok:
            return ok, out
        store.artifacts_add(user_id, chat_id, a["title"], kind, rel)
        return True, f"saved artifact: {rel}"
    if name.startswith("browser.") or name == "desktop.screenshot":
        return _browser(user_id, name, a, sandbox)
    if name == "goal.add":
        gid = store.goal_add(user_id, a["title"], a.get("subtitle", ""),
                             a.get("section", "goal"))
        return True, f"goal {gid} added"
    if name == "idea.add":
        iid = store.idea_add(user_id, a["title"], a.get("body", ""))
        return True, f"idea {iid} added"
    if name == "cron.add":
        cid = store.cron_add(user_id, a["prompt"], a["cron"])
        return True, f"cron {cid} added"
    if name == "memory.write":
        cur = store.memory_read(user_id, "MEMORY")
        store.memory_write(user_id, "MEMORY",
                           (cur + "\n" if cur else "") + a["text"])
        return True, "noted"
    if name == "read_skill":
        body = skills_mod.load_skill(cfg["sandbox_root"], user_id,
                                      a["skill_id"])
        return (bool(body), body or "skill not found")
    if name == "subagent.spawn":
        return _subagent(user_id, a["task"], store, sandbox, cfg)
    return False, f"unknown tool {name}"


def _browser(user_id, name, a, sandbox):
    global _pages
    if name == "desktop.screenshot":
        res = sandbox.run(
            user_id, "DISPLAY=:1 scrot -o /tmp/d.png && base64 -w0 "
            "/tmp/d.png")
        if res.get("rc") != 0:
            return _out(res)
        png = base64.b64decode((res["out"] or "").strip())
        return _screenshot_to_file(sandbox, user_id, png, "desktop")
    try:
        page = _page(user_id, sandbox)
        if name == "browser.open":
            page.navigate(a["url"])
        elif name == "browser.snapshot":
            return True, page.snapshot()
        elif name == "browser.click":
            page.click(int(a["uid"]))
        elif name == "browser.type":
            page.type_text(int(a["uid"]), a["text"])
        elif name == "browser.scroll":
            page.scroll(int(a.get("dy", -600)))
        elif name == "browser.back":
            page.back()
        elif name == "browser.newtab":
            import requests
            base = page.base_url.rstrip("/")
            requests.put(base + "/new?url=" + a.get("url", "about:blank"),
                         timeout=10)
            _drop_page(user_id)
        elif name == "browser.submit":
            page.press_key("Return")
        elif name == "browser.screenshot":
            png = page.screenshot()
            return _screenshot_to_file(sandbox, user_id, png, "page")
        else:
            return False, f"unknown browser tool {name}"
        return True, "ok"
    except Exception as exc:  # noqa: BLE001 - stale page ref, retry once
        _drop_page(user_id)
        return False, f"browser error: {exc!r}"[:300]


def _subagent(user_id, task, store, sandbox, cfg):
    global _sem
    with _sem_lock:
        if _sem is None:
            _sem = threading.Semaphore(int(cfg.get("subagent_max", 4)))
    if not _sem.acquire(blocking=False):
        return False, "subagent limit reached; try later"
    try:
        from .loop import run_turn
        chat = store.chat_create(user_id, task[:60], "side")
        seen = []

        def emit(t, p):
            store.events_append(chat["id"], t, p)
            if t == "assistant_message":
                seen.append(p.get("text", ""))

        run_turn(user_id, chat["id"], task, store=store, sandbox=sandbox,
                 cfg=cfg, emit=emit, gate=cfg.get("_gate"), depth=1)
        return True, (seen[-1] if seen else "(no answer)")[:4000]
    finally:
        _sem.release()
