"""Tool registry: OpenAI function schemas, classes, and execution.

Paths default under /home/guest/workspace inside the sandbox (volume-
backed, host-visible). fs/shell run via sandbox.run(); desktop.* tools
drive the sandbox X display through :mod:`agentcore.desktop`.
"""
import base64
import io
import json
import os
import re
import shlex
import time

from . import account_settings, builtin_docs, cards, chat_images, desktop, exec_env, project_tools, rewind, tool_args, web_tools
from .web_tools import SCHEMAS as _WEB_SCHEMAS
from . import skills as skills_mod
from . import extension_management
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
#: shell.readonly is class ``read`` -- no approval card -- so its guard
#: must hold on its own (audit S-2). Characters that chain, substitute,
#: redirect or break the line are refused outright; a quoted argument may
#: still carry them in ``shell``, which asks first.
_READONLY_META = re.compile(r"[;|&`$()<>\n\r]")
#: find primaries that act on what they match, not just report it.
_FIND_MUTATORS = {"-delete", "-exec", "-execdir", "-ok", "-okdir",
                  "-fprint", "-fprint0", "-fprintf", "-fls"}
#: The only git subcommands that never write a ref, the index or a file.
_GIT_READ = {"status", "log", "diff", "show", "rev-parse", "ls-files",
             "blame", "describe", "shortlog"}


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
    _fn("chat.recall", "Search your own chats: one row per match "
        "(chat+seq handle, type, lines= total, two-line snippet), "
        "never a body. Omit query to walk recent rows. Drill "
        "into a handle with chat.read_at. Read-only; another "
        "user's chat does not exist here.",
        {"query": _P, "chat_id": _P, "after": _I,
         "max_bytes": _I}),
    _fn("chat.read_at", "Drill into chat.recall handles at line "
        "precision: refs are \"chat_id:seq\", lines is \"A-B\" "
        "over the stored payload (absent = whole payload when it "
        "fits). Every block is labelled with its own address. "
        "Read-only.",
        {"refs": {"type": "array", "items": _P}, "lines": _P,
         "max_bytes": _I}, ["refs"]),
]

TOOL_SCHEMAS = [
    _fn("chat.attachments", "List files posted in this chat. in_window means the model has the image now.", {}, []),
    _fn("chat.show_attachment", "Reopen a picture by id from chat.attachments for vision this turn. Replaces the previous frame.",
        {"id": _I}, ["id"]),
    _fn("fs.list", "List files at path (default workspace root).",
        {"path": _P}),
    _fn("fs.read", "Read a text file.", {"path": _P}, ["path"]),
    _fn("fs.read_image", "Read an image file so the model can see it "
        "(attached, <=1024px JPEG q85). gh #64.",
        {"path": _P}, ["path"]),
    _fn("audio.transcribe", "Transcribe posted English speech locally. Sends text to this model.",
        {"id": _I}, ["id"]),
    _fn("audio.inspect", "Measure an audio attachment posted by the user in this chat. "
        "Returns codec, channels, sample rate and duration in seconds when known.",
        {"id": _I}, ["id"]),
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
    _fn("desktop.drag", "Drag left button from x1,y1 to x2,y2 (content area).",
        {"x1": _I, "y1": _I, "x2": _I, "y2": _I},
        ["x1", "y1", "x2", "y2"]),
    _fn("desktop.cursor", "Report pointer location."),
    _fn("desktop.windows", "List windows (id, desktop, pid, geometry, title)."),
    _fn("desktop.focus", "Focus window by id.", {"id": _P}, ["id"]),
    _fn("desktop.open", "Launch desktop app command.", {"app": _P}, ["app"]),
    _fn("desktop.zoom", "Screenshot w x h region at x,y.",
        {**_XY, "w": _I, "h": _I}, ["x", "y", "w", "h"]),
    _fn("goal.add", "Track a goal or tracking item.",
        {"title": _P, "subtitle": _P,
         "section": {"type": "string", "enum": ["goal", "tracking"]}},
        ["title"]),
    _fn("idea.add", "Save an idea.", {"title": _P, "body": _P},
        ["title"]),
    _fn("feed.post", "Post a Feed item only when genuinely helpful.",
        {"title": _P, "body": _P,
         "kind": {"type": "string", "enum": ["work_done", "found", "alert"]},
         "important": {"type": "boolean"}},
        ["title", "kind"]),
    _fn("cron.add", "Schedule a main-chat prompt: cron=seconds or HH:MM; "
        "once=true runs once; expires_in=seconds.",
        {"prompt": _P, "cron": _P, "once": {"type": "boolean"},
         "expires_in": _I}, ["prompt", "cron"]),
    _fn("cron.list", "List scheduled tasks."),
    _fn("cron.cancel", "Delete scheduled task by id.", {"id": _I}, ["id"]),
    _fn("memory.write", "Append durable note to file: MEMORY (default), "
        "TOOLS (machine quirks), AGENTS (workflow), or USER (user facts).",
        {"text": _P, "file": _P}, ["text"]),
    _fn("memory.forget", "Remove lines matching text from memory file (default MEMORY).",
        {"text": _P, "file": _P}, ["text"]),
    _fn("persona.write", "Save user-approved persona: name, optional SOUL.md, "
        "optional IDENTITY.md note.",
        {"name": _P, "soul": _P, "identity": _P},
        ["name"]),
    _fn("artifact.save", "Save Library artifact from text content or sandbox from_path.",
        {"title": _P, "kind": _P, "content": _P, "from_path": _P},
        ["title", "kind"]),
    _fn("message.attach", "Show a sandbox file immediately in chat (with optional title, caption).",
        {"path": _P, "title": _P, "caption": _P}, ["path"]),
    _fn("secret.exec", "Run sandbox cmd with stored secret id piped to stdin (masked in output).",
        {"id": _P, "cmd": _P}, ["id", "cmd"]),
    _fn("subagent.spawn", "Delegate a bounded task to a separate chat and return its result (no nesting).",
        {"task": _P}, ["task"]),
    _fn("project.add", "Start a project (a whole body of work, not one task; "
        "add follow-up work to an existing project with project.note). Check "
        "project.status first. Pass title, checkable spec, verbatim owner ask, "
        "and criteria [{text, origin: "
        "'owner'|'manager'}] covering every owner clause. If a project exists, "
        "repeat with separate=true only for a distinct body of work.",
        {"title": _P, "spec": _P, "ask": _P,
         "separate": {"type": "boolean"},
         "criteria": {"type": "array", "items": {
             "type": "object", "properties": {
                 "text": _P, "origin": {"type": "string",
                                        "enum": ["owner", "manager"]}},
             "required": ["text", "origin"]}}},
        ["title", "spec"]),
    _fn("project.status", "Read one project (project_id) or list yours: "
        "status, review reason, chat_id/manager_chat_id, stint, last report.",
        {"project_id": _I}),
    _fn("project.evidence", "Read worker tool calls/outputs for a project "
        "in order; paginate with after_seq.",
        {"project_id": _I, "after_seq": _I, "limit": _I},
        ["project_id"]),
    _fn("project.note", "Send the worker an instruction or add new work to a "
        "project (resumes done/review/waiting projects with a fresh stint). "
        "Pass verbatim ask and criteria [{text, origin}] for new requirements.",
        {"project_id": _I, "note": _P, "ask": _P,
         "criteria": {"type": "array", "items": {
             "type": "object", "properties": {
                 "text": _P, "origin": {"type": "string",
                                        "enum": ["owner", "manager"]}},
             "required": ["text", "origin"]}}},
        ["project_id", "note"]),
    _fn("project.submit", "Submit a project to the owner for review (only the "
        "owner marks done). Pass summary, evidence (checks YOU ran this turn — "
        "not worker claims), not_done (gaps vs ask/spec), and verdicts "
        "[{n, verdict: met|unmet, how}] for checklist projects (owner criteria "
        "must be met).",
        {"project_id": _I, "summary": _P,
         "evidence": {"type": "array", "items": _P}, "not_done": _P,
         "verdicts": {"type": "array", "items": {
             "type": "object", "properties": {
                 "n": _I, "verdict": {"type": "string",
                                      "enum": ["met", "unmet"]},
                 "how": _P}}}},
        ["project_id", "summary", "evidence", "not_done"]),
    _fn("project.archive", "Archive a finished project (restore=true brings it back).",
        {"project_id": _I, "restore": {"type": "boolean"}},
        ["project_id"]),
    _fn("project.stop", "Permanently stop a live project and tell the owner why.",
        {"project_id": _I, "reason": _P}, ["project_id", "reason"]),
]

if not SUBAGENT_ENABLED:
    _HIVE_TOOLS = {"subagent.spawn", "project.add", "project.status",
                   "project.evidence", "project.note", "project.submit",
                   "project.stop", "project.archive"}
    TOOL_SCHEMAS = [s for s in TOOL_SCHEMAS
                    if s["function"]["name"] not in _HIVE_TOOLS]

TOOL_SCHEMAS += skills_mod.SCHEMAS + [builtin_docs.SCHEMA] + exec_env.SCHEMAS + _CHAT_SCHEMAS + _WEB_SCHEMAS
_WEB_TOOLS = web_tools.NAMES
_CHAT_TOOLS = {s["function"]["name"] for s in _CHAT_SCHEMAS}
# gh #47: per-call render caps for chat.read's tool surface.
_CHAT_LIMIT = 200
_CHAT_CAP = 12000

# gh #71: recall budgets and snippet shape. The footer announces
# bytes=used/budget so the model sees what it spent -- the
# skill-read announce-truncation house rule (skills.READ_CAP). Snippets cut on LINE
# boundaries: a char cut would break the line addressing the
# drill is built on.
_RECALL_ROWS = 200
_RECALL_BYTES = 2000
_READAT_BYTES = 8000
_RECALL_SNIP = 2
_FOOTER_MAX = 72
_RECALL_TYPES = ("user_message", "assistant_message", "system",
                 "tool_call", "tool_result", "thinking")


_IDENTITY_SCHEMAS = [
    _fn("identity.set", "Update display name ('' resets) and/or avatar "
        "(avatar_attachment_id, 0 resets, or avatar_from_path).",
        {"name": _P, "avatar_attachment_id": _I, "avatar_from_path": _P}, []),
]


def schemas_for(cfg):
    return _tool_schemas(cfg) + extension_management.schemas(cfg)


def _tool_schemas(cfg):
    """gh #47: the per-turn tool surface. cross_chat_reads off
    REBUILDS the list without the chat.* tools -- acceptance:
    "tool schemas rebuilt, not just refused" -- so the model never
    sees a tool it cannot call. Default on; the Settings toggle
    writes the same column."""
    if cfg.get("_event_task"):
        return []
    drop = set() if cfg.get("cross_chat_reads", 1) else (set(_CHAT_TOOLS) | {"project.evidence"})
    if cfg.get("_delegated_child"):
        drop.add("subagent.spawn")
    if cfg.get("_web") is None:
        drop |= _WEB_TOOLS
    schemas = [s for s in TOOL_SCHEMAS if s["function"]["name"] not in drop]
    broker = cfg.get("_extension_broker")
    if broker is not None and "_extension_uid" in cfg:
        uid = cfg["_extension_uid"]
        leases = cfg["_extension_leases"] = broker.available(uid)
        schemas += broker.schemas(uid, leases)
    if cfg.get("_engine") is not None:
        schemas += project_tools.schemas(cfg, SUBAGENT_ENABLED)
        if cfg.get("_project_brief") is None:
            schemas += account_settings.SCHEMAS + _IDENTITY_SCHEMAS + cards.SCHEMAS
    if cfg.get("_live_trigger_chat"):
        schemas.append(_fn("trigger.manage",
                           "Register an event task for a local push source. Scripts run "
                           "troubadour trigger fire ID --event-id KEY --payload FILE. "
                           "The task evaluates data without tools and chooses whether to notify. "
                           "Create requires prompt. Update can change prompt or active. "
                           "List returns current tasks. Rotate replaces a trigger's capability.",
                           {"action": {"type": "string", "enum": ["list", "create", "update",
                                                                  "rotate", "delete"]},
                            "prompt": _P, "active": {"type": "boolean"}, "id": _I,
                            "source": {"type": "object", "description": "Create only. Public HTTPS "
                                       "SSE with explicit event IDs or change-only JSON polling. "
                                       "Use poll only when push is unavailable. No credentials.",
                                       "properties": {"url": _P, "mode": {"type": "string",
                                                      "enum": ["sse", "poll"]},
                                                      "interval": {"type": "integer",
                                                                   "description": "Poll seconds"}},
                                       "required": ["url", "mode"]}}, ["action"]))
    return schemas


def _chat_list(store, user_id, a):
    show_ag = bool(a.get("show_agent") or a.get("show_internal"))
    rows = store.chats_list(user_id, include_internal=show_ag)
    if not show_ag:
        rows = [r for r in rows if r.get("kind") != "agent"]
    lines = [f"id={r['id']} ref=#Chat_{r['id']} title={r['title']!r} "
             f"kind={r['kind']}{' internal=true' if r.get('internal') else ''} "
             f"updated={r['updated_at']}"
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
    capped = None
    gone = rewind.hidden_ids(store, rows)  # #258: withdrawn rows are not history
    for r in (x for x in rows if x["id"] not in gone):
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
            capped = rows.index(r)  # #280: resume before it, skipped rows too
            break
        lines.append(line)
        total += len(line) + 1
    used = rows if capped is None else rows[:capped]
    nxt = used[-1]["seq"] if used else after
    tail = f"next_after={nxt} more={'true' if (more or capped is not None) else 'false'}"
    head = f"chat {target}: {len(lines)} events after seq {after}"
    return True, head + "\n" + "\n".join(lines) + "\n" + tail


def _recall_text(t, p):
    """The searchable and drillable bytes of one event row: the
    payload text chat.read drops today -- args for a call, output
    for a result, reasoning for thinking (gh #71)."""
    if t in ("user_message", "assistant_message", "system",
             "thinking"):
        return str(p.get("text") or "")
    if t == "tool_result":
        return str(p.get("output") or "")
    if t == "tool_call":
        return json.dumps(p.get("args") or {}, sort_keys=True)
    return ""


def _recall_row(r, names):
    """One scout row: address handle, type (and tool name/status),
    the payload's total line count, and a snippet cut on LINE
    boundaries. Tool names resolve within the scanned page -- the
    chat.read names-map precedent; the drill carries the rest.
    """
    p = r.get("payload") or {}
    lines = _recall_text(r["type"], p).splitlines()
    extra = ""
    if r["type"] == "tool_call":
        extra = f" {p.get('name') or '?'}"
    elif r["type"] == "tool_result":
        nm = names.get(p.get("call_id")) or "?"
        extra = f" {nm} {'ok' if p.get('ok') else 'fail'}"
    snip = " ⏎ ".join(lines[:_RECALL_SNIP])
    return (f"chat {r['chat_id']} seq {r['seq']} {r['type']}"
            f"{extra} lines={len(lines)} | {snip}")


def _chat_recall(store, user_id, a):
    """gh #71 scout: one bounded row per match over the user's own
    events. The owner predicate joins through chats.user_id INSIDE
    the WHERE (store.events_recall): filtering a cross-user scan
    afterwards would make result counts an existence oracle. A
    scoped chat not yours and a chat not there answer identically,
    the chat.read no-oracle rule."""
    target = None
    if a.get("chat_id") not in (None, ""):
        try:
            target = int(str(a["chat_id"]).strip())
        except ValueError:
            return False, "chat not found"
        if store.chat_get(user_id, target) is None:
            return False, "chat not found"
    budget = min(max(int(a.get("max_bytes") or _RECALL_BYTES), 64),
                 20000)
    after = max(int(a.get("after") or 0), 0)
    q = str(a.get("query") or "").strip()
    like = (q.replace("\\", "\\\\").replace("%", "\\%")
            .replace("_", "\\_")) if q else None
    rows = store.events_recall(user_id, like=like, chat_id=target,
                               types=_RECALL_TYPES,
                               after_id=after, limit=_RECALL_ROWS)
    names = {r["payload"].get("call_id"): r["payload"].get("name")
             for r in rows if r["type"] == "tool_call"}
    kept: list = []
    consumed = after
    stopped = False
    gone = rewind.hidden_ids(store, rows)  # #258: withdrawn rows are not history
    for r in rows:
        if r["id"] in gone:  # passed over like a read row, so paging moves on
            consumed = r["id"]
            continue
        row = _recall_row(r, names)
        body = "\n".join(kept + [row]) + "\n"
        if len(body.encode()) + _FOOTER_MAX > budget:
            stopped = True
            break
        kept.append(row)
        consumed = r["id"]
    if not kept and rows and consumed == after:
        # an unfittable first row still advances: paging never stalls
        consumed = rows[0]["id"]
    more = stopped or len(rows) >= _RECALL_ROWS
    body = ("\n".join(kept) + "\n") if kept else ""
    footer = (f"{len(kept)} matches · next_after={consumed} · "
              f"bytes=0/{budget}")
    used = len((body + footer).encode())
    footer = (f"{len(kept)} matches · next_after={consumed} · "
              f"bytes={used}/{budget}") + (
        " · more=true" if more else "")
    return True, body + footer


def _readat_span(s):
    """Parse a lines= value: \"A-B\" or \"N\"; anything else means
    whole-payload (no span)."""
    m = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", str(s or ""))
    if not m:
        return None
    lo = int(m.group(1))
    hi = int(m.group(2) or lo)
    return (lo, hi) if hi >= lo else None


def _chat_read_at(store, user_id, a):
    """gh #71 drill: line ranges over a stored payload, addressed
    by the chat:seq handle the scout hands out. Every block names
    its own address so a quoted line can be cited back exactly.
    An unowned ref and a missing one produce no block at all, and
    an all-dead call answers the identical `chat not found` -- the
    response never says which kind of dead it was."""
    refs = a.get("refs")
    if isinstance(refs, str):
        refs = [refs]
    budget = min(max(int(a.get("max_bytes") or _READAT_BYTES), 256),
                 32000)
    span = _readat_span(a.get("lines"))
    blocks: list = []
    touched: set = set()
    used = 0
    for ref in [str(x) for x in (refs or [])][:8]:
        cid, _, sq = ref.partition(":")
        try:
            chat_id, seq = int(cid), int(sq)
        except ValueError:
            continue
        if store.chat_get(user_id, chat_id) is None:
            continue
        row = store.event_at(chat_id, seq)
        if row is None or rewind.hidden_ids(store, [row]):  # #258
            continue
        t = row["type"]
        text = _recall_text(t, row.get("payload") or {})
        lines = text.splitlines() or [""]
        total = len(lines)
        lo = max(1, span[0]) if span else 1
        hi = min(total, span[1]) if span else total
        chunk: list = []
        for ln in (lines[lo - 1:hi] if lo <= hi else []):
            head = (f"chat {chat_id} seq {seq} {t} lines "
                    f"{lo}-{lo + len(chunk)} (of {total})")
            probe = head + "\n" + "\n".join(chunk + [ln])
            if len((probe + "\n").encode()) > budget - 80:
                break
            chunk.append(ln)
        b_eff = lo + len(chunk) - 1
        head = (f"chat {chat_id} seq {seq} {t} lines "
                f"{lo}-{b_eff} (of {total})")
        block = head + ("\n" + "\n".join(chunk) if chunk else "")
        if chunk and b_eff < hi:
            block += (f"\n[{total - b_eff} more lines remain; "
                      "ask with lines=]")
        if used + len(block.encode()) > budget:
            break
        blocks.append(block)
        used += len(block.encode())
        touched.add(chat_id)
    if not blocks:
        return False, "chat not found"
    for chat_id in sorted(touched):
        store.chat_touch(user_id, chat_id)
    return True, "\n\n".join(blocks)

TOOL_CLASS = {
    "settings.get": "read", "settings.set": "write",
    "audio.inspect": "read", "audio.transcribe": "write",
    "fs.list": "read", "fs.read": "read", "fs.read_image": "read",
    "shell.readonly": "read",
    "chat.attachments": "read", "chat.show_attachment": "read",
    "chat.list": "read", "chat.read": "read",
    "chat.recall": "read", "chat.read_at": "read",
    "desktop.screenshot": "read", "desktop.cursor": "read",
    "desktop.windows": "read", "desktop.zoom": "read",
    **skills_mod.CLASSES,
    builtin_docs.TOOL_NAME: "read",
    "env.list": "read",
    "node.exec": "write",
    "shell": "write", "fs.write": "write", "desktop.click": "write",
    "desktop.key": "write", "desktop.type": "write",
    "desktop.scroll": "write", "desktop.move": "write",
    "desktop.drag": "write", "desktop.focus": "write",
    "desktop.open": "write", "goal.add": "write", "idea.add": "write",
    "cron.add": "write", "cron.list": "read", "cron.cancel": "write",
    "memory.write": "write", "artifact.save": "write",
    "memory.forget": "write",
    "persona.write": "sensitive-write",
    "identity.set": "write",
    "feed.post": "write", "message.attach": "write",
    cards.NAME: "read",
    cards.SAVE_NAME: "write",
    cards.LIST_NAME: "read",
    "secret.exec": "write", "subagent.spawn": "write",
    "project.status": "read", "project.evidence": "read",
    "project.add": "write", "project.note": "write",
    "project.submit": "write", "project.stop": "write",
    "project.archive": "write", "project.cycle": "write",
    "project.todo_report": "read", "project.ask_manager": "read",
    "web.search": "read", "web.read": "read",
}


def tool_class(name, args):
    """Resolve the approval class for a validated call."""
    if name == "trigger.manage":
        return "read" if args.get("action") == "list" else "sensitive-write"
    if name in exec_env.NAMES:
        return exec_env.tool_class(name, args)
    if name == "settings.set" and account_settings.sensitive(args):
        return "sensitive-write"
    if name == "project.cycle" and isinstance(args, dict) and args.get("action") == "status":
        return "read"
    return TOOL_CLASS.get(name, "write")


def approval_purpose(user_id, name, args, store):
    """One owner for the gate card's purpose line (gh #48).

    persona.write replaces a file the user also edits in Settings, so
    its card shows the before/after of SOUL.md; every other tool keeps
    the original name + JSON form verbatim."""
    if name == "node.exec" and str(args.get("op", "")).strip() == "desktop.input":
        return (f"Control node {args.get('node_id')} once and share the resulting screenshot "
                "with the configured model provider? The screen may contain private information. "
                "Allow always, if enabled, applies only to this node and operation.")
    if name == "node.exec" and str(args.get("op", "")).strip() == "desktop.screenshot":
        return (f"Share a screenshot from node {args.get('node_id')} with the configured "
                "model provider for this turn? It may contain private information. "
                "Allow always, if enabled, applies only to this node and operation.")
    if name == "settings.set":
        return account_settings.purpose(args)
    if name == "persona.write":
        soul = str(args.get("soul") or "")
        old = store.memory_read(user_id, "SOUL")
        return (f"persona.write: name {args.get('name')!r}; replaces "
                f"SOUL.md ({len(old)} -> {len(soul)} chars). "
                f"Now: {old[:60]!r} -> then: {soul[:120]!r}")
    return f"{name} " + json.dumps(args)[:140]


def _path(p):
    """Map a tool path to an absolute sandbox path.

    Absolute paths pass through. A relative one lands under the
    workspace; only leading ``./`` segments are dropped -- ``lstrip``
    of the characters ``./`` also ate the dot of ``.gitignore`` and
    ``.config`` and silently wrote a different file (audit T-1).
    """
    p = p or "."
    if p.startswith("/"):
        return p
    while p.startswith("./"):
        p = p[2:]
    return WS if p in ("", ".") else f"{WS}/{p}"


def _readonly_refusal(cmd):
    """Why ``cmd`` may not run as shell.readonly, or None when it may.

    The refusal text names the first word only (never echoes the whole
    command back into the transcript).
    """
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return "unparseable command"
    first = toks[0] if toks else ""
    if first not in _READONLY_FIRST:
        return f"not allowlisted: {first}"
    if _READONLY_META.search(cmd):
        return f"not allowlisted: {first} (no chaining, redirects or line breaks)"
    if first == "find" and _FIND_MUTATORS.intersection(toks):
        return "not allowlisted: find with an action primary"
    if first == "file" and {"-C", "--compile"}.intersection(toks):
        return "not allowlisted: file -C"
    if first == "git":
        sub = toks[1] if len(toks) > 1 else ""
        if sub not in _GIT_READ:
            return f"not allowlisted: git {sub or '(no subcommand)'}"
        if any(t.startswith(("--output", "--exec")) for t in toks[2:]):
            return "not allowlisted: git option writes or executes"
    return None


def _out(res):
    text = (res.get("out") or "") + (res.get("err") or "")
    return res.get("rc") == 0, text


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
    bad = tool_args.argument_error(name, args)
    if bad is not None:
        return False, bad
    try:
        return _execute(user_id, name, args, store, sandbox, cfg, chat_id)
    except Exception as exc:  # noqa: BLE001 - tool errors are data
        return False, f"tool error: {exc!r}"[:500]


def _execute(user_id, name, args, store, sandbox, cfg, chat_id):
    if name.startswith("ext_"):
        broker = cfg.get("_extension_broker")
        lease = cfg.get("_extension_leases", {}).get(name)
        if broker is None or not lease or lease.user_id != user_id:
            return False, "Extension unavailable"
        return broker.dispatch(user_id, lease, args, cfg.get("_card_emit"))
    if name in extension_management.ACTIONS:
        return extension_management.execute(user_id, name, args, cfg)
    a = args or {}
    if name == "trigger.manage":
        from . import trigger_tools
        return trigger_tools.execute(user_id, a, store, sandbox, cfg)
    if name == cards.NAME:
        return cards.emit_card(user_id, a, store, cfg.get("_card_emit"))
    if name == cards.SAVE_NAME:
        return cards.save_template(user_id, a, store)
    if name == cards.LIST_NAME:
        return cards.list_templates(user_id, store)
    if name == builtin_docs.TOOL_NAME:
        return builtin_docs.execute(a, store=store, user_id=user_id)
    if name in exec_env.NAMES:
        return exec_env.execute(name, a, user_id, store, sandbox, cfg)
    if name in project_tools.NAMES:
        return project_tools.execute(name, user_id, a, store, cfg, chat_id)
    if name == "audio.transcribe":
        from .builtin_audio import transcribe_attachment
        return transcribe_attachment(store, sandbox, user_id, chat_id, a.get("id"))
    if name == "audio.inspect":
        from .builtin_audio import inspect_attachment
        return inspect_attachment(store, sandbox, user_id, chat_id, a.get("id"))
    if name == "settings.get":
        return True, json.dumps(account_settings.public(store, user_id))
    if name == "settings.set":
        return True, json.dumps(account_settings.apply(store, user_id, a))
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
        why = _readonly_refusal(cmd)
        if why:
            return False, why
        return _out(sandbox.run(user_id, cmd))
    if name == "secret.exec":
        vault = cfg.get("_vault")
        if vault is None:
            return False, "secret vault not configured"
        value = vault.get_value(user_id, a["id"])
        if value is None:
            return False, f"unknown secret {a['id']!r}"
        return _out(sandbox.run(user_id, a["cmd"], stdin=value,
                                secrets={a["id"]: value}))
    if name == "fs.list":
        return _out(sandbox.run(user_id, f"ls -la {shlex.quote(_path(a.get('path')))}"))
    if name == "fs.read":
        return _out(sandbox.run(user_id, f"cat {shlex.quote(_path(a['path']))}"))
    if name == "fs.read_image":
        # gh #64: the whole output IS the resolved path -- the loop
        # attaches it (gh #77 capture convention). A missing file
        # fails here; undecodable bytes fail loudly in the loop.
        path = _path(a["path"])
        res = sandbox.run(user_id, f"test -f {shlex.quote(path)}")
        if res.get("rc") != 0:
            return False, f"no such file: {a['path']}"
        return True, path
    if name == "fs.write":
        return _write_b64(sandbox, user_id, _path(a["path"]),
                          (a.get("content") or "").encode())
    if name == "artifact.save":
        slug = re.sub(r"[^a-z0-9]+", "-", a["title"].lower()).strip("-")
        kind = re.sub(r"[^a-z0-9]+", "", a["kind"].lower())[:8] or "txt"
        rel = f"workspace/artifacts/{slug}.{kind}"
        if a.get("from_path"):
            res = sandbox.run(
                user_id, f"base64 -w0 {shlex.quote(_path(a['from_path']))}")
            if res.get("rc") != 0:
                return _out(res)
            data = base64.b64decode((res.get("out") or "").strip())
            cap = getattr(cfg.get("_uploads"), "MAX_BYTES", 0)
            if cap and len(data) > cap:
                return False, f"file exceeds the {cap // (1024 * 1024)} MB cap"
        elif a.get("content") is not None:
            data = str(a["content"]).encode()
        else:
            return False, "give content (text) or from_path (a sandbox file)"
        ok, out = _write_b64(sandbox, user_id, f"/home/guest/{rel}", data)
        if not ok:
            return ok, out
        store.artifacts_add(user_id, chat_id, a["title"], kind, rel)
        return True, f"saved artifact: {rel}"
    if name.startswith("desktop."):
        return desktop.execute(name, a, sandbox, user_id, cfg=cfg)
    if name in _WEB_TOOLS:
        return web_tools.execute(name, a, cfg.get("_web"))
    if name == "goal.add":
        gid = store.goal_add(user_id, a["title"], a.get("subtitle", ""),
                             a.get("section", "goal"))
        return True, f"goal {gid} added"
    if name == "idea.add":
        iid = store.idea_add(user_id, a["title"], a.get("body", ""),
                             source="agent")
        return True, f"idea {iid} added"
    if name in ("cron.add", "cron.list", "cron.cancel"):
        return _cron_tool(name, a, store, user_id)
    if name == "persona.write":
        pname = str(a.get("name") or "").strip()
        soul = a.get("soul")
        if not pname or len(pname) > 40:
            return False, "name must be 1..40 characters"
        if soul is not None and not str(soul).strip():
            return False, "soul text is required when provided"
        store.set_agent_name(user_id, pname)
        if soul is not None:
            store.memory_write(user_id, "SOUL", str(soul))
        ident = str(a.get("identity") or "").strip()
        if ident:
            cur = store.memory_read(user_id, "IDENTITY")
            store.memory_write(user_id, "IDENTITY",
                               cur.rstrip() + "\n\n" + ident)
        if soul is not None:
            return True, (f"persona set: name {pname!r}; SOUL.md "
                          f"{len(str(soul))} chars")
        return True, f"persona name set: {pname!r}"
    if name == "identity.set":
        if not any(k in a for k in ("name", "avatar_attachment_id", "avatar_from_path")):
            return False, "provide name, avatar_attachment_id, or avatar_from_path"
        changed = []
        if "name" in a:
            pname = str(a.get("name") or "").strip()
            if len(pname) > 40:
                return False, "name must be 0..40 characters"
            store.set_agent_name(user_id, pname)
            changed.append(f"name={pname or 'Assistant'!r}")
        if "avatar_from_path" in a and a.get("avatar_from_path"):
            ok, row = publish_file(user_id, sandbox, store, cfg, chat_id,
                                   str(a["avatar_from_path"]), "agent-avatar")
            if not ok:
                return False, row
            if not str(row.get("mime") or "").startswith("image/"):
                return False, "avatar_from_path must be an image file"
            store.set_agent_avatar(user_id, row["id"])
            changed.append(f"avatar=#{row['id']}")
        elif "avatar_attachment_id" in a:
            try:
                aid = int(a["avatar_attachment_id"])
            except (TypeError, ValueError):
                return False, "avatar_attachment_id must be an integer"
            try:
                store.set_agent_avatar(user_id, None if aid <= 0 else aid)
            except Exception as exc:  # noqa: BLE001
                return False, str(exc)
            changed.append("avatar=reset" if aid <= 0 else f"avatar=#{aid}")
        return True, "identity updated: " + ", ".join(changed)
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
    if name in skills_mod.NAMES:
        return skills_mod.execute(name, a, store, cfg["sandbox_root"],
                                  user_id, sandbox=sandbox)
    if name == "subagent.spawn":
        if not SUBAGENT_ENABLED:
            return False, "subagents disabled"
        if cfg.get("_delegated_child"):
            return False, "nested subagent delegation is not available"
        return _subagent(user_id, a["task"], store, sandbox, cfg)
    if name.startswith("project."):
        if not SUBAGENT_ENABLED:
            return False, "projects disabled"
        return _project_tool(name, user_id, a, store, cfg, chat_id)
    if name == "message.attach":
        ok, row = publish_file(user_id, sandbox, store, cfg, chat_id,
                               a["path"], a.get("title"))
        return (True, json.dumps(row)) if ok else (False, row)
    if name in ("chat.attachments", "chat.show_attachment"):
        return chat_images.execute(store, user_id, chat_id, name, a, cfg)
    if name in _CHAT_TOOLS:
        if not cfg.get("cross_chat_reads", 1):
            return False, "chat reads are off (Settings -> Agent)"
        if name == "chat.list":
            return _chat_list(store, user_id, a)
        if name == "chat.recall":
            return _chat_recall(store, user_id, a)
        if name == "chat.read_at":
            return _chat_read_at(store, user_id, a)
        return _chat_read(store, user_id, a)
    return False, f"unknown tool {name}"


def _cron_tool(name, a, store, user_id):
    """cron.add / cron.list / cron.cancel (gh #11: the agent could add a task
    but never see, stop or expire one)."""
    if name == "cron.list":
        rows = store.cron_list(user_id)
        if not rows:
            return True, "no scheduled tasks"
        out = []
        for c in rows:
            nxt = time.strftime("%Y-%m-%d %H:%M", time.localtime(c["next_run"]))
            exp = (" · expires " + time.strftime("%Y-%m-%d %H:%M",
                                                  time.localtime(c["expires"]))
                   if c.get("expires") else "")
            fails = f" · {c['failures']} failures in a row" if c.get("failures") else ""
            last = f" · last {c['last_status']}" if c.get("last_status") else ""
            sched = f"once, after {c['cron']}" if c.get("once") else f"every {c['cron']}"
            out.append(f"{c['id']}. {sched} · next {nxt}"
                       f" · {'on' if c['active'] else 'OFF'}{fails}{last}{exp}"
                       f"\n   {str(c['prompt'])[:200]}")
        return True, "\n".join(out)
    if name == "cron.cancel":
        try:
            store.cron_delete(user_id, int(a.get("id")))
        except (TypeError, ValueError):
            return False, "give the task's id (cron.list shows them)"
        return True, f"scheduled task {a.get('id')} deleted"
    expires = None
    try:
        if a.get("expires_in"):
            expires = time.time() + int(a["expires_in"])
    except (TypeError, ValueError):
        return False, "expires_in is a number of seconds"
    cid = store.cron_add(user_id, a["prompt"], a["cron"], expires=expires,
                         once=bool(a.get("once")))
    return True, f"cron {cid} added" + (" (runs once)" if a.get("once") else
                                        " (expires)" if expires else "")


def _subagent(user_id, task, store, sandbox, cfg):
    from .loop import run_turn, subagent_cfg
    chat = store.chat_create(user_id, task[:60], "agent", internal=True)
    seen = []
    # gh #22: report the child's terminal error, not "(no answer)".
    last_end: list = [None]

    def emit(t, p):
        store.events_append(chat["id"], t, p)
        if t == "assistant_message":
            seen.append(p.get("text", ""))
        if t in ("assistant_message", "error"):
            last_end[0] = (t, p)

    sub_cfg = dict(subagent_cfg(cfg), _delegated_child=True)
    if cfg.get("_desktop_broker") is not None:
        sub_cfg["_desktop_broker"] = cfg["_desktop_broker"]
        sub_cfg["_desktop_role"] = "subagent"
        sub_cfg["_desktop_holder"] = f"subagent:{chat['id']}"
        sub_cfg["_desktop_parent_holder"] = cfg.get("_desktop_holder") or (
            f"project:{cfg['_project']}:worker" if cfg.get("_project") else f"main:{user_id}:manager"
        )
        if cfg.get("_project"):
            sub_cfg["_desktop_project_id"] = cfg["_project"]
    try:
        # run_turn builds its context from persisted chat events.
        emit("user_message", {"text": task})
        run_turn(user_id, chat["id"], task, store=store,
                 sandbox=sandbox, cfg=sub_cfg, emit=emit,
                 gate=cfg.get("_gate"), depth=1)
    except Exception as exc:  # noqa: BLE001 - the transcript must close
        # gh #22: run_turn leaves the closing row to its caller.
        said = f"subagent failed: {exc!r}"[:400]
        emit("error", {"text": said})
    finally:
        if sub_cfg.get("_desktop_broker") is not None:
            sub_cfg["_desktop_broker"].release_holder(
                user_id, sub_cfg["_desktop_holder"])
    # The UI turns the trailing internal-chat marker into an Open transcript link.
    mark = f"\n[agent chat {chat['id']}]"
    if last_end[0] is not None and last_end[0][0] == "error":
        # gh #22: a turn that ended on an error is a failed call, and the
        # parent model is told why rather than handed "(no answer)".
        why = str(last_end[0][1].get("text") or "error")
        return False, f"subagent ended on an error: {why}{mark}"
    answer = seen[-1] if seen else "(no answer)"
    return True, f"{answer}{mark}"


def publish_file(user_id, sandbox, store, cfg, chat_id, path, title=None):
    """Copy a sandbox file out through the upload path and store its row.

    Returns ``(True, row)`` or ``(False, message)``. The one way a file the
    agent has becomes something the person can see: ``message.attach`` and
    the explicit desktop screenshot both go through it, so the same file
    types, size cap, owner scoping and storage apply to every preview.
    """
    up = cfg.get("_uploads")
    if up is None:
        return False, "uploads not configured"
    res = sandbox.run(user_id, f"base64 -w0 {shlex.quote(_path(path))}")
    if res.get("rc") != 0:
        return _out(res)
    data = base64.b64decode((res.get("out") or "").strip())
    stem = str(path).rstrip("/").rsplit("/", 1)[-1]
    ext = os.path.splitext(stem)[1].lower()
    name = title or stem
    if title and ext and not os.path.splitext(title)[1]:
        # gh #62: a title without an extension (e.g. identity.set's
        # hardcoded "agent-avatar") must not discard the real one: the
        # upload allow-list keys acceptance off the name's extension, so
        # an extensionless title rejected every file. A title that
        # already carries an extension is stored exactly as given.
        name = title + ext
    try:
        fields = up.save_upload(user_id, name, io.BytesIO(data))
    except up.UploadError as exc:
        return False, str(exc)
    return True, store.attachment_add(user_id, chat_id, fields["name"],
                                      fields["mime"], fields["size"],
                                      fields["path"], direction="assistant")


_project_public = project_tools.project_public
_project_tool = project_tools.project_tool
