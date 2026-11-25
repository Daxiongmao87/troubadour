"""Tool registry: OpenAI function schemas, classes, and execution.

Paths default under /home/guest/workspace inside the sandbox (volume-
backed, host-visible). fs/shell run via sandbox.run(); desktop.* tools
drive the sandbox X display through :mod:`agentcore.desktop`.
"""
import base64
import io
import json
import re
import shlex
import threading
import time

from . import desktop
from . import skills as skills_mod
try:
    from server import config as _scfg
    SUBAGENT_ENABLED = bool(getattr(_scfg, 'SUBAGENT_ENABLED', False))
except Exception:
    import os as _os
    SUBAGENT_ENABLED = _os.environ.get(
        'TROUBADOUR_SUBAGENT_ENABLED', 'false') == 'true'

WS = "/home/guest/workspace"
_READONLY_FIRST = {"ls", "cat", "grep", "head", "tail", "wc", "find",
                   "pwd", "whoami", "git", "du", "df", "file"}
_sem: threading.Semaphore | None = None
_sem_lock = threading.Lock()


def _fn(name, desc, props=None, required=None):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props or {},
                       "required": required or []}}}


_P = {"type": "string"}
_I = {"type": "integer"}
_XY = {"x": _I, "y": _I}
_CHAT_SCHEMAS = [
    _fn("chat.list", "List your own chats: id, title, kind, "
        "updated. The agent's own transcripts are hidden unless "
        "show_agent.",
        {"show_agent": {"type": "boolean"}}),
    _fn("chat.read", "Read one of your own chats, compacted to "
        "text: user/assistant/system lines, tool rows as "
        "name+status only. Paginate with after=<next_after>. "
        "Read-only; another user's chat does not exist here.",
        {"chat_id": _P, "after": _I, "limit": _I}, ["chat_id"]),
]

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
    _fn("desktop.screenshot", "Screenshot the whole virtual desktop."),
    _fn("desktop.click", "Click at desktop pixel x,y (1600x900). "
        "button 1=left 2=middle 3=right; clicks=2 double-clicks.",
        {**_XY, "button": _I, "clicks": _I}, ["x", "y"]),
    _fn("desktop.key", "Press a key combo, xdotool syntax "
        "(e.g. Return, ctrl+l, alt+F4).", {"combo": _P}, ["combo"]),
    _fn("desktop.type", "Type text into the focused window.",
        {"text": _P}, ["text"]),
    _fn("desktop.scroll", "Scroll at x,y by amount notches.",
        {**_XY, "direction": {"type": "string",
                              "enum": ["up", "down", "left", "right"]},
         "amount": _I}, ["x", "y", "direction"]),
    _fn("desktop.move", "Move the pointer to x,y.", _XY, ["x", "y"]),
    _fn("desktop.drag", "Drag with left button from x1,y1 to x2,y2; "
        "acts on application content (WM titlebars ignore synthetic "
        "drags on this display).",
        {"x1": _I, "y1": _I, "x2": _I, "y2": _I},
        ["x1", "y1", "x2", "y2"]),
    _fn("desktop.cursor", "Report the pointer location."),
    _fn("desktop.windows", "List windows: id, desktop, pid, geometry, "
        "title."),
    _fn("desktop.focus", "Activate a window by id from desktop.windows.",
        {"id": _P}, ["id"]),
    _fn("desktop.open", "Launch an app command on the desktop.",
        {"app": _P}, ["app"]),
    _fn("desktop.zoom", "Screenshot a w x h region at x,y for detail.",
        {**_XY, "w": _I, "h": _I}, ["x", "y", "w", "h"]),
    _fn("goal.add", "Track a goal or tracking item.",
        {"title": _P, "subtitle": _P,
         "section": {"type": "string", "enum": ["goal", "tracking"]}},
        ["title"]),
    _fn("idea.add", "Save an idea.", {"title": _P, "body": _P},
        ["title"]),
    _fn("feed.post", "Surface a Feed item to the user ONLY when "
        "genuinely helpful and worth the interruption; at most one per "
        "night.", {"title": _P, "body": _P,
                   "kind": {"type": "string",
                            "enum": ["work_done", "found", "alert"]},
                   "important": {"type": "boolean"}},
        ["title", "kind"]),
    _fn("cron.add", "Schedule a recurring prompt: seconds or HH:MM.",
        {"prompt": _P, "cron": _P}, ["prompt", "cron"]),
    _fn("memory.write", "Append a durable note to a memory file. "
        "file selects the destination: MEMORY.md durable facts "
        "(default), TOOLS.md this machine's quirks and workarounds, "
        "AGENTS.md how work gets done here, USER.md only what the "
        "user told you about themselves.",
        {"text": _P, "file": _P}, ["text"]),
    _fn("memory.forget", "Delete every line of a memory file that "
        "mentions a phrase - the user's 'forget X' lands here. file "
        "defaults to MEMORY; answers how many lines went.",
        {"text": _P, "file": _P}, ["text"]),
    _fn("persona.write", "Write the persona the user approved with "
        "you: your name and your SOUL.md (replaces it), plus an "
        "optional line appended to IDENTITY.md. Call it only after "
        "the user has agreed to every part.",
        {"name": _P, "soul": _P, "identity": _P},
        ["name", "soul"]),
    _fn("artifact.save", "Save a kept artifact file.",
        {"title": _P, "kind": _P, "content": _P},
        ["title", "kind", "content"]),
    _fn("message.attach", "Attach a file from the sandbox workspace "
        "to your reply; the user sees it as an attachment. Same file "
        "types and size cap as user uploads.",
        {"path": _P, "title": _P}, ["path"]),
    _fn("read_skill", "Load a skill's body by id.", {"skill_id": _P},
        ["skill_id"]),
    _fn("secret.exec", "Run a shell command in the sandbox with a "
        "stored secret piped to its stdin: id is the secret's name "
        "(never its value), cmd the command, e.g. cmd='gh auth login "
        "--with-token'. The secret value is masked out of the output.",
        {"id": _P, "cmd": _P}, ["id", "cmd"]),
    _fn("subagent.spawn", "Run a subtask in a side chat (depth 1).",
        {"task": _P}, ["task"]),
]

if not SUBAGENT_ENABLED:
    TOOL_SCHEMAS = [s for s in TOOL_SCHEMAS
                    if s["function"]["name"] != "subagent.spawn"]

TOOL_SCHEMAS = TOOL_SCHEMAS + _CHAT_SCHEMAS
_CHAT_TOOLS = {s["function"]["name"] for s in _CHAT_SCHEMAS}
# gh #47: per-call render caps for chat.read's tool surface.
_CHAT_LIMIT = 200
_CHAT_CAP = 12000
# gh #46: read_skill body cap in characters; truncation is announced
# to the model rather than silently dropped.
_SKILL_CAP = 32768


def schemas_for(cfg):
    """gh #47: the per-turn tool surface. cross_chat_reads off
    REBUILDS the list without the chat.* tools -- acceptance:
    "tool schemas rebuilt, not just refused" -- so the model never
    sees a tool it cannot call. Default on; the Settings toggle
    writes the same column."""
    if cfg.get("cross_chat_reads", 1):
        return TOOL_SCHEMAS
    return [s for s in TOOL_SCHEMAS
            if s["function"]["name"] not in _CHAT_TOOLS]


def _chat_list(store, user_id, a):
    rows = store.chats_list(user_id)
    if not a.get("show_agent"):
        # gh #64: the machine transcript is the agent's working record,
        # not one of the user's threads, so it stays off the list until
        # the call asks for it. ``side`` is NOT hidden -- that is the
        # user's own chat, and #35's toggle was always about this kind.
        rows = [r for r in rows if r.get("kind") != "agent"]
    lines = [f"id={r['id']} title={r['title']!r} "
             f"kind={r['kind']} updated={r['updated_at']}"
             for r in rows]
    return True, f"{len(rows)} chats\n" + "\n".join(lines)


def _chat_read(store, user_id, a):
    try:
        target = int(str(a["chat_id"]).strip())
    except (KeyError, ValueError):
        return False, "chat not found"
    if store.chat_get(user_id, target) is None:
        # The same-user boundary IS the query predicate: a foreign
        # id and a missing id return the identical string, so the
        # tool cannot be probed for other users' chat existence.
        return False, "chat not found"
    after = int(a.get("after") or 0)
    limit = min(max(int(a.get("limit") or _CHAT_LIMIT), 1),
                _CHAT_LIMIT)
    rows = store.events_after(target, after, limit=limit + 1)
    more = len(rows) > limit
    rows = rows[:limit]
    store.chat_touch(user_id, target)
    names: dict = {}
    lines: list = []
    total = 0
    capped = False
    for r in rows:
        t, p = r["type"], r.get("payload") or {}
        if t == "user_message":
            line = f"user: {(p.get('text') or '')[:280]}"
        elif t == "assistant_message":
            line = f"assistant: {(p.get('text') or '')[:280]}"
        elif t == "system":
            line = f"system: {(p.get('text') or '')[:280]}"
        elif t == "tool_call":
            names[p.get("call_id")] = p.get("name") or "?"
            continue  # the row shows as name+status at its result
        elif t == "tool_result":
            nm = names.get(p.get("call_id"), "?")
            line = f"tool {nm} -> " \
                   f"{'ok' if p.get('ok') else 'fail'}"
        else:
            continue  # deltas, thinking, status, summary, errors
        if total + len(line) > _CHAT_CAP:
            capped = True
            break
        lines.append(line)
        total += len(line) + 1
    nxt = rows[len(lines) - 1]["seq"] if capped else (
        rows[-1]["seq"] if rows else after)
    tail = f"next_after={nxt} more={'true' if (more or capped) else 'false'}"
    head = f"chat {target}: {len(lines)} events after seq {after}"
    return True, head + "\n" + "\n".join(lines) + "\n" + tail

TOOL_CLASS = {
    "fs.list": "read", "fs.read": "read", "shell.readonly": "read",
    "chat.list": "read", "chat.read": "read",
    "desktop.screenshot": "read", "desktop.cursor": "read",
    "desktop.windows": "read", "desktop.zoom": "read", "read_skill": "read",
    "shell": "write", "fs.write": "write", "desktop.click": "write",
    "desktop.key": "write", "desktop.type": "write",
    "desktop.scroll": "write", "desktop.move": "write",
    "desktop.drag": "write", "desktop.focus": "write",
    "desktop.open": "write", "goal.add": "write", "idea.add": "write",
    "cron.add": "write", "memory.write": "write", "artifact.save": "write",
    "memory.forget": "write",
    "persona.write": "sensitive-write",
    "feed.post": "write", "message.attach": "write",
    "secret.exec": "write", "subagent.spawn": "write",
}


def approval_purpose(user_id, name, args, store):
    """One owner for the gate card's purpose line (gh #48).

    persona.write replaces a file the user also edits in Settings, so
    its card shows the before/after of SOUL.md; every other tool keeps
    the original name + JSON form verbatim."""
    if name == "persona.write":
        soul = str(args.get("soul") or "")
        old = store.memory_read(user_id, "SOUL")
        return (f"persona.write: name {args.get('name')!r}; replaces "
                f"SOUL.md ({len(old)} -> {len(soul)} chars). "
                f"Now: {old[:60]!r} -> then: {soul[:120]!r}")
    return f"{name} " + json.dumps(args)[:140]


def _path(p):
    p = p or "."
    if not p.startswith("/"):
        p = f"{WS}/{p.lstrip('./')}"
    return p


def _out(res):
    text = (res.get("out") or "") + (res.get("err") or "")
    return res.get("rc") == 0, text[:6000]


def _write_b64(sandbox, user_id, path, data: bytes):
    q = shlex.quote(path)
    res = sandbox.run(
        user_id, f"mkdir -p $(dirname {q}) && base64 -d > {q}",
        stdin=base64.b64encode(data).decode())
    return _out(res)


def _screenshot_to_file(sandbox, user_id, png: bytes, prefix):
    name = f"{prefix}-{int(time.time())}.png"
    path = f"{WS}/screenshots/{name}"
    ok, text = _write_b64(sandbox, user_id, path, png)
    return ok, (path if ok else text)


def execute(user_id, name, args, store, sandbox, cfg, chat_id):
    """Run one tool; returns (ok, output-text)."""
    try:
        return _execute(user_id, name, args, store, sandbox, cfg, chat_id)
    except Exception as exc:  # noqa: BLE001 - tool errors are data
        return False, f"tool error: {exc!r}"[:500]


def _execute(user_id, name, args, store, sandbox, cfg, chat_id):
    a = args or {}
    if name == "feed.post":
        post = cfg.get("_feed_post")
        if post is None:
            return False, "feed unavailable"
        row = post(user_id, a["kind"], a["title"], a.get("body", ""),
                   chat_id=chat_id, important=bool(a.get("important")))
        return True, ("feed item stored" if row
                      else "suppressed by the proactive dial")
    if name == "shell":
        return _out(sandbox.run(user_id, a["cmd"]))
    if name == "shell.readonly":
        cmd = a["cmd"].strip()
        first = cmd.split()[0] if cmd.split() else ""
        if first not in _READONLY_FIRST or re.search(r"[;|&`$(]", cmd):
            return False, f"not allowlisted: {first}"
        return _out(sandbox.run(user_id, cmd))
    if name == "secret.exec":
        vault = cfg.get("_vault")
        if vault is None:
            return False, "secret vault not configured"
        value = vault.get_value(a["id"])
        if value is None:
            return False, f"unknown secret {a['id']!r}"
        return _out(sandbox.run(user_id, a["cmd"], stdin=value,
                                secrets={a["id"]: value}))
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
    if name.startswith("desktop."):
        return desktop.execute(name, a, sandbox, user_id)
    if name == "goal.add":
        gid = store.goal_add(user_id, a["title"], a.get("subtitle", ""),
                             a.get("section", "goal"))
        return True, f"goal {gid} added"
    if name == "idea.add":
        iid = store.idea_add(user_id, a["title"], a.get("body", ""),
                             source="agent")
        return True, f"idea {iid} added"
    if name == "cron.add":
        cid = store.cron_add(user_id, a["prompt"], a["cron"])
        return True, f"cron {cid} added"
    if name == "persona.write":
        pname = str(a.get("name") or "").strip()
        soul = str(a.get("soul") or "")
        if not pname or len(pname) > 40:
            return False, "name must be 1..40 characters"
        if not soul.strip():
            return False, "soul text is required"
        store.set_agent_name(user_id, pname)
        store.memory_write(user_id, "SOUL", soul)
        ident = str(a.get("identity") or "").strip()
        if ident:
            cur = store.memory_read(user_id, "IDENTITY")
            store.memory_write(user_id, "IDENTITY",
                               cur.rstrip() + "\n\n" + ident)
        return True, (f"persona set: name {pname!r}; SOUL.md "
                      f"{len(soul)} chars")
    if name == "memory.write":
        # gh #68: notes get a destination; a machine quirk belongs
        # in TOOLS.md, not the flat list. An unknown name raises
        # StoreError, which execute() answers as a tool error.
        target = str(a.get("file") or "MEMORY").strip().upper()
        cur = store.memory_read(user_id, target)
        store.memory_write(user_id, target,
                           (cur + "\n" if cur else "") + a["text"])
        return True, f"noted in {target.lower()}.md"
    if name == "memory.forget":
        # gh #68: 'forget X' prunes the lines, never the whole file.
        needle = str(a.get("text") or "").strip().lower()
        if not needle:
            return False, "text is required"
        target = str(a.get("file") or "MEMORY").strip().upper()
        cur = store.memory_read(user_id, target)
        kept = [ln for ln in cur.splitlines()
                if needle not in ln.lower()]
        gone = len(cur.splitlines()) - len(kept)
        store.memory_write(user_id, target,
                           "\n".join(kept) + ("\n" if kept else ""))
        return True, f"forgot {gone} line(s) from {target.lower()}.md"
    if name == "read_skill":
        body = skills_mod.load_skill(cfg["sandbox_root"], user_id,
                                      a["skill_id"])
        if not body:
            return False, "skill not found"
        if len(body) > _SKILL_CAP:
            return True, (body[:_SKILL_CAP]
                          + "\n[skill body truncated]")
        return True, body
    if name == "subagent.spawn":
        if not SUBAGENT_ENABLED:
            return False, "subagents disabled"
        return _subagent(user_id, a["task"], store, sandbox, cfg)
    if name == "message.attach":
        up = cfg.get("_uploads")
        if up is None:
            return False, "uploads not configured"
        res = sandbox.run(
            user_id, f"base64 -w0 {shlex.quote(_path(a['path']))}")
        if res.get("rc") != 0:
            return _out(res)
        data = base64.b64decode((res.get("out") or "").strip())
        title = a.get("title") or a["path"].rstrip("/").rsplit("/", 1)[-1]
        try:
            fields = up.save_upload(user_id, title, io.BytesIO(data))
        except up.UploadError as exc:
            return False, str(exc)
        row = store.attachment_add(user_id, chat_id, fields["name"],
                                   fields["mime"], fields["size"],
                                   fields["path"], direction="assistant")
        return True, json.dumps(row)
    if name in _CHAT_TOOLS:
        if not cfg.get("cross_chat_reads", 1):
            return False, "chat reads are off (Settings -> Agent)"
        if name == "chat.list":
            return _chat_list(store, user_id, a)
        return _chat_read(store, user_id, a)
    return False, f"unknown tool {name}"


def _subagent(user_id, task, store, sandbox, cfg):
    global _sem
    with _sem_lock:
        if _sem is None:
            _sem = threading.Semaphore(int(cfg.get("subagent_max", 4)))
    if not _sem.acquire(blocking=False):
        return False, "subagent limit reached; try later"
    try:
        from .loop import run_turn
        chat = store.chat_create(user_id, task[:60], "agent")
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
