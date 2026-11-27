"""Agent engine: turn submission, event emission, approval gate, cron.

One turn per chat at a time; a message sent mid-turn joins a FIFO
queue (gh #24) and runs when the running turn releases. Turns run in
threads because the agent loop is blocking (requests + docker). Events
append to the Store and fan out through the hub.
"""
import base64
import json
import logging
import re
import shlex
import threading
import time

from . import config
from . import uploads
from .db import StoreError
from .feed import feed_post

log = logging.getLogger("troubadour.engine")

# UI-only event frames: published live, never stored (gh #23, #24).
_TRANSIENT = {"assistant_delta", "queued", "unqueued"}

#: Seconds between the approval gate's looks at the turn's Stop signal
#: (audit E-2). Short enough that Stop feels immediate, long enough that
#: a parked gate costs nothing; the decision itself wakes the wait at once.
_GATE_POLL_S = 0.25

#: gh #72: the machine verdict line a project supervision turn ends on.
_VERDICT = re.compile(r"\[project:\s*(done|needs-input|continue)\]")


class Engine:
    def __init__(self, store, manager, hub, vault=None):
        self.store = store
        self.manager = manager
        self.hub = hub
        self.vault = vault
        self._pending: dict[int, dict] = {}
        self._busy: set[int] = set()
        self._stops: dict[int, threading.Event] = {}
        self._queue: dict[int, list[dict]] = {}
        self._qid = 0
        self._lock = threading.Lock()
        # gh #72: project supervision state. The semaphore is the
        # concurrency ceiling (projects and subagents share the one
        # subagent_max); the live set guards against double-launch.
        self._project_sem = threading.Semaphore(int(config.SUBAGENT_MAX))
        self._project_live: set[int] = set()
        self._project_lock = threading.Lock()

    # -- events -----------------------------------------------------------------

    def emit(self, chat_id: int, type: str, payload: dict) -> dict:
        if type in _TRANSIENT:
            # gh #23/#24: UI-only frames. Never stored — deltas would
            # flood the log, and queued rows live in the engine plus
            # the snapshot endpoint; stored rows stay the transcript.
            self.hub.publish(chat_id, {"id": None, "chat_id": chat_id,
                                       "seq": None, "type": type,
                                       "payload": payload,
                                       "created_at": time.time()})
            return {}
        row = self.store.events_append(chat_id, type, payload)
        self.hub.publish(chat_id, row)
        return row

    def events_after(self, user_id: int, chat_id: int, after: int):
        if self.store.chat_get(user_id, chat_id) is None:
            return []
        return self.store.events_after(chat_id, after)

    # -- turns --------------------------------------------------------------------

    def submit_user_message(self, user_id: int, chat_id: int, text: str,
                            source: str = "user",
                            label: str | None = None,
                            attachments: list | None = None,
                            qid: int | None = None) -> None:
        """Run now, or queue the message if a turn is running (#24).

        source="engine" (gh #42) marks machine-authored instructions:
        they run the same turn machinery but are never attributed to,
        or replayed as, human turns. label is the UI-safe short name.
        attachments (gh #45) is a list of uploaded-attachment ids; every
        id must belong to this user, or the whole message is refused
        with a stored error and the turn never starts.
        qid (gh #74) is the client's optimistic-row id: a valid one is
        kept so the queued frame or the echo retires exactly that row;
        absent or malformed, the engine allocates its own.
        """
        text = (text or "").strip()
        chat = self.store.chat_get(user_id, chat_id)
        if (not text and not (attachments or [])) or chat is None:
            return
        atts: list[dict] = []
        for a in (attachments or []):
            try:
                row = self.store.attachment_get(int(a))
            except (TypeError, ValueError):
                row = None
            if row is None or row["user_id"] != user_id:
                self.emit(chat_id, "error",
                          {"text": "attachment not found"})
                return
            atts.append({"id": row["id"], "name": row["name"],
                         "mime": row["mime"], "size": row["size"]})
        if self.store.paused(user_id):
            # gh #39: a paused agent refuses outright - stored error,
            # not queued, no sandbox ensure, no LLM call.
            self.emit(chat_id, "error", {"text": "agent paused"})
            return
        qid = (qid if isinstance(qid, int) and not isinstance(qid, bool)
               and qid > 0 else None)
        item = None
        with self._lock:
            if chat_id in self._busy:
                if qid is None:
                    self._qid += 1
                    qid = self._qid
                item = {"qid": qid, "user_id": user_id,
                        "text": text, "source": source, "label": label,
                        "attachments": atts}
                self._queue.setdefault(chat_id, []).append(item)
            else:
                self._busy.add(chat_id)
                self._stops[chat_id] = threading.Event()
        if item is not None:
            payload = {"qid": item["qid"], "text": item["text"]}
            if atts:
                payload["attachments"] = atts
            self.emit(chat_id, "queued", payload)
            return
        self._start_turn_guarded(user_id, chat_id, text, chat,
                                 source=source, label=label,
                                 attachments=atts, qid=qid)

    def _start_turn_guarded(self, user_id: int, chat_id: int, text: str,
                            chat: dict, **kw) -> None:
        """:meth:`_start_turn` for a chat already claimed busy; a start
        that raises releases the claim (audit E-1).

        The claim is taken before the echo row is written and the turn
        thread spawned. Either can fail (a locked database, no threads
        left); an unreleased claim parked every later message in the
        queue behind a turn that never existed. Failure is logged,
        released, and told to the user -- never raised into the caller.
        """
        try:
            self._start_turn(user_id, chat_id, text, chat, **kw)
        except Exception:  # noqa: BLE001 - any start failure must unclaim
            log.exception("turn failed to start")
            try:
                self.emit(chat_id, "error",
                          {"text": "That message could not be started. "
                                   "Nothing ran; send it again."})
            except Exception:  # noqa: BLE001 - the store is what failed
                pass
            self._release(chat_id)

    def _start_turn(self, user_id: int, chat_id: int, text: str,
                    chat: dict, qid: int | None = None,
                    source: str = "user", label: str | None = None,
                    attachments: list | None = None) -> None:
        """Caller claimed busy: echo, auto-title, run in a thread.

        gh #42: source="engine" turns carry their origin in the stored
        payload (so no surface renders them as human turns) and never
        claim the chat's auto-title.
        """
        payload: dict = {"text": text}
        if source != "user":
            payload["source"] = source
        if label:
            payload["label"] = label
        if qid is not None:
            payload["qid"] = qid
        if attachments:
            payload["attachments"] = attachments
        self.emit(chat_id, "user_message", payload)
        if source == "user" and chat["title"] == "New chat":
            # gh #45: an attachment-only turn has no first line to name
            # it; the stored file name is the honest title instead.
            first = (" ".join(text.splitlines()[0].split())[:48].strip()
                     if text else "")
            if not first and attachments:
                first = str(attachments[0]["name"])[:48].strip()
            if first:
                self.store.chat_set_title_if_default(user_id, chat_id,
                                                     first)
        threading.Thread(target=self._run_turn, daemon=True,
                         args=(user_id, chat_id, text, source,
                               attachments)).start()

    def _cfg(self, user_id: int) -> dict:
        cfg = dict(self.store.settings_get(user_id))
        # gh #49: the per-user budget wins; 0 falls through to the
        # host default so the operator can set a fleet-wide window
        # without touching every account.
        cfg["compact_chars"] = (int(cfg.get("compact_chars") or 0)
                                or config.COMPACT_CHARS)
        cfg["timeout"] = config.LLM_TIMEOUT_S
        cfg["sandbox_root"] = config.SANDBOX_ROOT
        cfg["subagent_max"] = config.SUBAGENT_MAX
        # gh #72: the project ceilings travel on the same cfg rail;
        # config owns the numbers, the tools read them from here.
        cfg["project_max_turns"] = config.PROJECT_MAX_TURNS
        cfg["project_budget_chars"] = config.PROJECT_BUDGET_CHARS
        # gh #58: token-based compaction inputs. The window resolves
        # account -> host env -> endpoint discovery -> default, and
        # the source travels so the loop can say out loud when the
        # chain bottomed out at the conservative default.
        cfg["compact_enabled"] = config.COMPACT_ENABLED
        cfg["max_output_tokens"] = config.MAX_OUTPUT_TOKENS
        cfg["compact_margin_tokens"] = config.COMPACT_MARGIN_TOKENS
        cfg["token_ratio"] = self.store.settings_token_ratio(
            user_id).get(cfg.get("model") or "")
        cfg["context_window"], cfg["context_window_source"] = \
            self._resolve_window(user_id, cfg)
        # gh #1: the host-side vault travels by reference, never by value;
        # tools resolve a secret name to its value only at exec time.
        cfg["_vault"] = self.vault
        # gh #43: the feed writer travels by reference like the vault;
        # the gate inside it stays the single owner of the dial.
        cfg["_feed_post"] = feed_post
        cfg["_uploads"] = uploads  # gh #45: attach stores through it
        # gh #72: the project tools need live turn machinery (note
        # rows, stop), so the engine travels by reference like the
        # vault. Only the project handlers reach through it.
        cfg["_engine"] = self
        return cfg

    def _resolve_window(self, user_id: int, cfg: dict) -> tuple[int, str]:
        """Context window in tokens plus the name of where it came from.

        gh #58: per-account Settings value first, then the host env
        override, then best-effort GET /models discovery (cached in
        the client; its answer is written through to Settings so the
        UI can show it), and finally the deliberately small built-in
        default. Discovery failing is a normal outcome, not an
        error: 22 of the owner's gateway's 24 models carry no window
        metadata at all.
        """
        win = int(cfg.get("context_window") or 0)
        if win:
            return win, "account"
        if config.CONTEXT_WINDOW:
            return int(config.CONTEXT_WINDOW), "env"
        from agentcore import client  # lazy, as with run_turn below
        try:
            win = client.discover_window(cfg) or 0
        except Exception:  # noqa: BLE001 -- resolution never kills a turn
            win = 0
        detected = int(cfg.get("context_window_detected") or 0)
        if win:
            if detected != win:
                # advisory cache for the Settings UI: a failed write
                # costs the placeholder text, never the turn.
                try:
                    self.store.settings_set_window_detected(user_id, win)
                except Exception:  # noqa: BLE001
                    pass
            return win, "discovered"
        if detected:
            try:
                self.store.settings_set_window_detected(user_id, 0)
            except Exception:  # noqa: BLE001
                pass
        return int(config.CONTEXT_WINDOW_DEFAULT), "default"

    def _run_turn(self, user_id: int, chat_id: int, text: str,
                  source: str = "user",
                  attachments: list | None = None) -> None:
        from agentcore.loop import run_turn
        cfg = self._cfg(user_id)
        cfg["_stop"] = self._stops.get(chat_id)
        if not cfg["base_url"] or not cfg["model"]:
            self.emit(chat_id, "error",
                      {"text": "set the LLM base URL and model in Settings"})
            self._release(chat_id)
            return
        try:
            self.manager.ensure(user_id)
        except Exception as exc:  # noqa: BLE001 - surface sandbox failure
            self.emit(chat_id, "error",
                      {"text": f"The sandbox could not start: {exc}"[:300]})
            self._release(chat_id)
            return
        if attachments:
            self._copy_to_sandbox(user_id, chat_id, attachments)
        seq0 = self.store.events_last_seq(chat_id)
        try:
            run_turn(user_id, chat_id, text, store=self.store,
                     sandbox=self.manager, cfg=cfg,
                     emit=lambda t, p: self.emit(chat_id, t, p),
                     gate=lambda tool, cls, args, purpose: self.gate(
                         user_id, chat_id, tool, cls, args, purpose))
            self._surface_done(user_id, chat_id, source, seq0)
        except Exception as exc:  # noqa: BLE001 - report every failure
            from agentcore import errtext
            from agentcore.client import LLMError
            if isinstance(exc, LLMError):
                # expected and actionable (endpoint down, bad key): one
                # line, no traceback (audit U-1)
                log.warning("turn failed: %s", exc)
            else:
                log.exception("turn failed")
            self.emit(chat_id, "error",
                      {"text": errtext.explain(exc, cfg.get("base_url"))})
        finally:
            self._release(chat_id)

    def _copy_to_sandbox(self, user_id: int, chat_id: int,
                         attachments: list) -> None:
        """gh #45: user uploads land in workspace/uploads/ inside the
        sandbox so shell/fs tools can read them on non-vision models
        (escape hatch). Names are row-id-prefixed: deterministic,
        collision-free, traceable to the attachment row. A failed copy
        is a loud error event; the turn itself proceeds.
        """
        from agentcore.tools import WS
        for att in attachments:
            try:
                # The turn carries the client projection {id,name,mime,
                # size}; the storage fields come from the store itself.
                row = self.store.attachment_get(att["id"])
                if row is None:
                    raise KeyError(f"attachment {att['id']} gone")
                data = self.store.attachment_abs_path(row).read_bytes()
                q = shlex.quote(f"{WS}/uploads/{row['id']}-{row['name']}")
                res = self.manager.run(
                    user_id,
                    f"mkdir -p $(dirname {q}) && base64 -d > {q}",
                    stdin=base64.b64encode(data).decode())
                if res.get("rc") != 0:
                    raise RuntimeError((res.get("err") or "copy failed")
                                       [:120])
            except Exception as exc:  # noqa: BLE001 - degrade loudly
                log.exception("attachment copy failed")
                self.emit(chat_id, "error",
                          {"text": "attachment copy to sandbox failed: "
                                   f"{exc!r}"[:200]})


    def _release(self, chat_id: int) -> None:
        nxt = None
        with self._lock:
            self._busy.discard(chat_id)
            self._stops.pop(chat_id, None)
            q = self._queue.get(chat_id)
            if q:
                nxt = q.pop(0)
                if not q:
                    self._queue.pop(chat_id, None)
                # Re-claim under the same lock: the drained message is
                # already a running turn, so submits cannot jump it.
                self._busy.add(chat_id)
                self._stops[chat_id] = threading.Event()
        if nxt is None:
            return
        chat = self.store.chat_get(nxt["user_id"], chat_id)
        if chat is None:
            self._release(chat_id)
            return
        if self.store.paused(nxt["user_id"]):
            # gh #39: paused mid-turn - queued messages do not run.
            self.emit(chat_id, "unqueued", {"qid": nxt["qid"]})
            self.emit(chat_id, "error", {"text": "agent paused"})
            self._release(chat_id)
            return
        self._start_turn_guarded(nxt["user_id"], chat_id, nxt["text"],
                                 chat, qid=nxt["qid"],
                                 source=nxt.get("source", "user"),
                                 label=nxt.get("label"),
                                 attachments=nxt.get("attachments"))

    def stop(self, user_id: int, chat_id: int) -> bool:
        """Signal the running turn to halt; True if one was running.

        Queued messages are untouched: Stop stops the current turn
        only (same semantics as force-send); cancel rows individually.
        """
        if self.store.chat_get(user_id, chat_id) is None:
            return False
        with self._lock:
            ev = self._stops.get(chat_id)
            running = chat_id in self._busy
        if ev and running:
            ev.set()
        return bool(ev and running)

    def queued(self, user_id: int, chat_id: int) -> list[dict]:
        """Pending messages for this chat (gh #24), oldest first."""
        with self._lock:
            # gh #45: pending rows mirror the live queued event, which
            # carries the attachment rows - reload must show the same.
            return [{"qid": i["qid"], "text": i["text"],
                     "attachments": i.get("attachments") or []}
                    for i in self._queue.get(chat_id, [])
                    if i["user_id"] == user_id]

    def queue_cancel(self, user_id: int, chat_id: int,
                     qid: int) -> bool:
        """Drop a pending message; True if it was still waiting."""
        with self._lock:
            q = self._queue.get(chat_id) or []
            item = next((i for i in q if i["qid"] == qid
                         and i["user_id"] == user_id), None)
            if item is None:
                return False
            q.remove(item)
            if not q:
                self._queue.pop(chat_id, None)
        self.emit(chat_id, "unqueued", {"qid": qid})
        return True

    def queue_force(self, user_id: int, chat_id: int, qid: int) -> bool:
        """Move a pending message to the front and stop the running
        turn so it is the next one to run (gh #24)."""
        with self._lock:
            q = self._queue.get(chat_id) or []
            item = next((i for i in q if i["qid"] == qid
                         and i["user_id"] == user_id), None)
            if item is None:
                return False
            self._queue[chat_id] = [item] + [i for i in q
                                             if i["qid"] != qid]
            ev = self._stops.get(chat_id)
            running = chat_id in self._busy
        if ev is not None and running:
            ev.set()
        return True

    def is_busy(self, chat_id: int) -> bool:
        with self._lock:
            return chat_id in self._busy

    def user_busy(self, user_id: int) -> bool:
        """True while ANY chat of this user is mid-turn (gh #40 guard).

        The reaper asks this before stopping a sandbox: a turn running
        docker exec through the tools is activity no user touch covers.
        """
        with self._lock:
            busy = set(self._busy)
        if not busy:
            return False
        for chat in self.store.chats_list(user_id):
            if chat["id"] in busy:
                return True
        return False

    def user_busy_human(self, user_id: int) -> bool:
        """True while a human-facing chat is mid-turn (gh #72).

        Project transcripts (kind="agent") are deliberately excluded:
        an overnight project is exactly the idle-time work the
        proactive passes are meant to run through. Counting it here
        would let a long project starve nightly, check-ins, and the
        heartbeat -- the same starvation class gh #67 addresses.
        user_busy() keeps its any-chat meaning for the sandbox
        reaper (gh #40), which must still see project turns.
        """
        with self._lock:
            busy = set(self._busy)
        if not busy:
            return False
        for chat in self.store.chats_list(user_id):
            if chat["id"] in busy and chat.get("kind") != "agent":
                return True
        return False

    def deliver_check_in(self, user_id, chat_id, interest_id, text, now,
                         important=False, update_key=None, watch_url=None):
        """Publish an eligible assistant update and guard against duplicates."""
        with self._lock:
            if chat_id in self._busy:
                return False
            settings = self.store.settings_get(user_id)
            allowed = ("all", "only-important") if important else ("all",)
            if settings["paused"] or settings["proactive"] not in allowed:
                return False
            active = {row["id"]: row for row in self.store.interest_list(user_id, now)
                      if row["state"] == "active"}
            if interest_id not in active:
                return False
            if watch_url and active[interest_id]["source"] != watch_url:
                return False
            if self.store.follow_up_sent(chat_id, interest_id, update_key):
                return True
            self.emit(chat_id, "assistant_message", {
                "text": text, "source": "engine", "follow_up_interest_id": interest_id,
                "follow_up_update_key": update_key,
            })
            return True

    def feed_post(self, user_id, kind, title, body, chat_id=None,
                  important=False, ref_id=None, deliver_at=None):
        return feed_post(user_id, kind, title, body, chat_id=chat_id,
                         important=important, ref_id=ref_id,
                         deliver_at=deliver_at)

    def _surface_done(self, user_id: int, chat_id: int, source: str,
                      seq0: int = 0) -> None:
        """gh #43: a user turn that did work while nobody watched earns
        one Feed row. Worth-surfacing = a stored tool_call or error in
        this turn's tail with zero live viewers; whether the row then
        arrives is owned by the proactive dial inside feed_post, never
        re-implemented here.
        """
        if source != "user":
            return
        if self.hub.count(chat_id) > 0:
            return
        tail = self.store.events_after(chat_id, seq0)
        has_tool = any(ev.get("type") == "tool_call" for ev in tail)
        err = next((ev for ev in reversed(tail)
                    if ev.get("type") == "error"), None)
        if not has_tool and err is None:
            return
        from .nightly import _digest_text
        body = _digest_text(tail)
        important = False
        if err is not None:
            important = True
            if not body:
                body = ((err.get("payload") or {}).get("text") or "")
        feed_post(user_id, "work_done", "Work done", body[:200],
                  chat_id=chat_id, important=important)

    # -- approval gate ---------------------------------------------------------------

    def gate(self, user_id: int, chat_id: int, tool: str, class_: str,
             args: dict, purpose: str) -> str:
        """Blocking approval request; returns allow_once|always|deny.

        Two audit fixes live here. E-4: the gate keeps a reference to
        its own slot and reads the answer from it -- it used to pop the
        slot from ``_pending`` after the wait, but resolve_approval had
        already popped it, so every decision came back as "deny". E-2:
        the wait watches the chat's Stop signal; Stop denies the card
        and frees the turn instead of leaving it parked until a restart.
        """
        approval_id = self.store.approvals_create(
            user_id, chat_id, tool, class_, args, purpose)
        slot = {"event": threading.Event(), "decision": None}
        with self._lock:
            self._pending[approval_id] = slot
            stop_ev = self._stops.get(chat_id)
        feed_post(user_id, "needs_you",
                  f"Approval needed: {tool}", purpose, chat_id=chat_id,
                  important=True, ref_id=approval_id)
        self.emit(chat_id, "approval_request",
                  {"approval_id": approval_id, "tool": tool,
                   "class": class_, "args": args, "purpose": purpose})
        try:
            while not slot["event"].wait(_GATE_POLL_S):
                if stop_ev is not None and stop_ev.is_set():
                    try:
                        self.resolve_approval(user_id, approval_id, "deny")
                    except (LookupError, StoreError):
                        pass  # a person decided in the same instant
                    break
        finally:
            with self._lock:
                self._pending.pop(approval_id, None)
        return slot["decision"] or "deny"

    def resolve_approval(self, user_id: int, approval_id,
                         decision: str) -> None:
        approval_id = int(approval_id)
        row = self.store.approvals_get(approval_id)
        if row is None or row["user_id"] != user_id:
            raise LookupError("approval not found")
        proj = None
        if row["chat_id"]:
            with self._lock:
                waiting = approval_id in self._pending
            if not waiting:
                proj = self.store.project_for_chat(row["chat_id"])
        if proj is not None and decision == "allow_once":
            # an unattended project never waits on a person: the retry
            # can only honour a standing grant, so "once" is a promise
            # nothing could keep (audit E-5)
            raise StoreError("a project runs unattended, so an approval "
                             "is a standing permission: choose Allow "
                             "always, or Deny")
        self.store.approvals_set(approval_id, decision)
        # gh #61: a needs_you Feed row names this approval. Decided
        # anywhere -- the Approvals tab or the chat's own card -- the row
        # is resolved too, and must stop counting as something to look
        # at. It stays in the list as history; only its unread state
        # clears.
        self.store.feed_mark_seen_ref(user_id, approval_id)
        with self._lock:
            slot = self._pending.pop(approval_id, None)
        if row["chat_id"]:
            self.emit(row["chat_id"], "approval_resolved",
                      {"approval_id": approval_id, "decision": decision})
        if slot:
            slot["decision"] = decision
            slot["event"].set()
        if proj is not None:
            self._tell_project(proj, row, decision)

    def _tell_project(self, proj: dict, row: dict, decision: str) -> None:
        """Put a person's answer where the parked project will read it.

        The unattended gate denied the call and parked the project; the
        decision arrives later with nobody waiting. It lands in the
        project's own transcript as an engine note (the project.note
        shape) and a waiting project is queued to check again.
        """
        tool = row["tool"]
        if decision == "deny":
            text = (f"The user denied {tool} (approval #{row['id']}). Do "
                    "not retry it: choose another approach, or report "
                    "[project: needs-input].")
        else:
            text = (f"The user approved {tool} (approval #{row['id']}) as "
                    "a standing permission. Retry it now.")
        self.emit(proj["chat_id"], "user_message",
                  {"text": text, "source": "engine",
                   "label": "Approval decision"})
        if proj["status"] == "waiting":
            self.store.project_set(proj["id"], {"status": "queued",
                                                "next_check_at":
                                                time.time()})

    # -- cron loop ---------------------------------------------------------------------

    def fire_cron(self, uid, cron, triggered_by="scheduler"):
        """Fire one cron occurrence: recorded, engine-sourced, watched.

        gh #69 run history: the cron_runs row opens 'running' and
        the watcher thread closes it with what actually happened.
        Returns the assistant chat the turn runs in.
        """
        chat_id = self.store.assistant_chat(uid)
        # gh #53: the digest may only carry what this cron turn
        # stores - capture the tip before submitting.
        seq0 = self.store.events_last_seq(chat_id)
        run_id = self.store.cron_run_start(cron["id"], uid, triggered_by)
        self.submit_user_message(uid, chat_id, cron["prompt"],
                                 source="engine",
                                 label="Scheduled task")
        threading.Thread(target=self._watch_cron_run,
                         args=(uid, chat_id, seq0, run_id),
                         daemon=True).start()
        return chat_id

    def _watch_cron_run(self, uid, chat_id, seq0, run_id):
        """Close one cron run row when its turn ends (gh #69).

        The status is the honest outcome: timeout (still busy when
        CRON_WAIT_S expires — gh #53, no digest is harvested from a
        half-finished turn), error, silent (the turn said nothing,
        gh #43), or ok — which alone also posts the quiet digest.
        """
        deadline = time.time() + config.CRON_WAIT_S
        while self.is_busy(chat_id) and time.time() < deadline:
            time.sleep(0.2)
        if self.is_busy(chat_id):
            self.store.cron_run_finish(run_id, "timeout")
            return
        evs = self.store.events_after(chat_id, seq0)
        if any(e.get("type") == "error" for e in evs):
            self.store.cron_run_finish(run_id, "error")
            return
        from .nightly import _digest_text
        text = _digest_text(evs)
        if not text:
            self.store.cron_run_finish(run_id, "silent")
            return
        self.store.cron_run_finish(run_id, "ok")
        feed_post(uid, "digest", "Cron summary", text[:200],
                  chat_id=chat_id, important=False)

    def cron_loop(self, stop: threading.Event) -> None:
        while not stop.wait(config.CRON_TICK_S):
            if not config.CRON_ENABLED:
                continue
            try:
                for cron in self.store.crons_due(time.time()):
                    # gh #39: a paused user's due occurrence is skipped
                    # (next_run still advances, so unpausing does not
                    # replay a backlog of missed runs at once).
                    self.store.cron_mark_run(cron["id"], cron["cron"])
                    if self.store.paused(cron["user_id"]):
                        continue
                    self.fire_cron(cron["user_id"], cron)
            except Exception:  # noqa: BLE001 - loop must not die
                log.exception("cron pass failed")

    def nightly_loop(self, stop: threading.Event) -> None:
        from . import nightly as _nightly
        _nightly.nightly_loop(stop)

    # -- sandbox lifecycle (gh #39) -----------------------------------------------------

    def warm_start(self) -> None:
        """Always-on startup pass: ensure() each active account's sandbox.

        "Active" is seen within WARM_ACTIVE_DAYS (audit H-1; 0 = every
        account). Sequential, one account at a time. A failure is logged
        and skipped so one broken account cannot stop the pass; paused
        users are left stopped.
        """
        days = config.WARM_ACTIVE_DAYS
        ids = (self.store.user_ids_seen_since(time.time() - days * 86400,
                                              limit=config.WARM_MAX)
               if days > 0 else self.store.user_ids())
        for uid in ids:
            if self.store.paused(uid):
                continue
            try:
                self.manager.ensure(uid)
            except Exception:  # noqa: BLE001 - per-account isolation
                log.exception("warm start failed for user %s", uid)

    # -- project supervision (gh #72) ---------------------------------------------

    def project_loop(self, stop: threading.Event) -> None:
        """Wake every PROJECT_TICK_S and launch due supervision checks.

        The loop never runs a turn itself: a due project gets one
        tick, and a tick launches and returns (blocker B1 -- one
        long project cannot starve the scheduler or the other
        projects).
        """
        while not stop.wait(config.PROJECT_TICK_S):
            if not config.PROJECT_ENABLED:
                continue
            try:
                for row in self.store.project_due(time.time()):
                    self._project_tick(row)
            except Exception:  # noqa: BLE001 - loop must not die
                log.exception("project supervision pass failed")

    def _project_backoff(self, checks: int) -> float:
        """Ladder rung for the next check; checks counts the
        supervision turns taken so far (1 = the turn that just ran).
        The last rung is terminal."""
        ladder = config.PROJECT_BACKOFF
        return float(ladder[min(max(int(checks), 1) - 1,
                                len(ladder) - 1)])

    def _project_tick(self, row: dict) -> None:
        """Launch one supervision check for a due project, return.

        At the ceiling (subagent_max) the project queues instead of
        failing: its next check simply advances by the same ladder.
        The chat's turn slot is claimed synchronously here, so "the
        tick submitted" is a fact the instant the tick returns, not a
        race against the thread scheduler.
        """
        pid = row["id"]
        backoff = self._project_backoff(row["checks"] or 1)
        if self.store.paused(row["user_id"]):
            # gh #39: a paused account's due check is deferred.
            self.store.project_set(
                pid, {"next_check_at": time.time() + backoff})
            return
        with self._project_lock:
            if pid in self._project_live:
                return
            if not self._project_sem.acquire(blocking=False):
                self.store.project_set(
                    pid, {"next_check_at": time.time() + backoff})
                return
            self._project_live.add(pid)
        chat_id = row["chat_id"]
        with self._lock:
            self._busy.add(chat_id)
            self._stops[chat_id] = threading.Event()
        seq0 = self.store.events_last_seq(chat_id)
        threading.Thread(target=self._project_turn,
                         args=(row, seq0, threading.Event()),
                         daemon=True).start()

    def _project_prompt(self, p: dict, checks: int) -> str:
        """The supervision instruction for one project turn."""
        return (
            f"Supervision check {checks} of {p['max_turns']} for your "
            f"project (id {p['id']}).\n"
            f"Title: {p['title']}\nSpec: {p['spec']}\n"
            f"Output spent: {p['spent_chars']} of {p['budget_chars']} "
            "characters.\n"
            "Continue the work toward the spec with your tools. If a "
            "step needs an approval nobody can give right now, say "
            "what you need instead of retrying it.\n"
            "End your reply with exactly one line, chosen from:\n"
            "[project: done] the spec is fully satisfied\n"
            "[project: continue] keep supervising later\n"
            "[project: needs-input] you cannot proceed without the "
            "user")

    def _project_gate(self, user_id, chat_id, tool, class_, args,
                      purpose, blocked: threading.Event) -> str:
        """Unattended approval: record, tell, deny (blocker B4).

        Nobody watches a project transcript at 3am. The request is
        stored as an approval and pushed to the Feed exactly like the
        attended gate, but the turn is never parked on an event no
        one will resolve: the model is denied, and the supervision
        instruction has told it to ask instead of retrying.
        """
        blocked.set()
        approval_id = self.store.approvals_create(
            user_id, chat_id, tool, class_, args, purpose)
        feed_post(user_id, "needs_you", f"Approval needed: {tool}",
                  purpose, chat_id=chat_id, important=True,
                  ref_id=approval_id)
        self.emit(chat_id, "approval_request",
                  {"approval_id": approval_id, "tool": tool,
                   "class": class_, "args": args, "purpose": purpose})
        return "deny"

    def _project_turn(self, row: dict, seq0: int,
                      blocked: threading.Event) -> None:
        """Run one supervision turn for one project, then classify it.

        The ceilings are checked before anything runs: a project out
        of turns or budget never spends a model call, and a late
        verdict cannot overwrite a failed or cancelled ledger.
        """
        pid, uid, chat_id = row["id"], row["user_id"], row["chat_id"]
        p = self.store.project_get(pid)
        checks = (p or row)["checks"]
        try:
            if p is None or p["status"] == "cancelled":
                return
            if p["checks"] >= p["max_turns"]:
                self._project_fail(p, "max supervision turns reached")
                return
            if p["spent_chars"] >= p["budget_chars"]:
                self._project_fail(p, "project output budget exhausted")
                return
            cfg = self._cfg(uid)
            if not cfg["base_url"] or not cfg["model"]:
                self._project_fail(p, "set the LLM base URL and model "
                                      "in Settings")
                return
            try:
                self.manager.ensure(uid)
            except Exception as ensure_exc:  # noqa: BLE001
                self._project_fail(
                    p, f"The sandbox could not start: {ensure_exc}"[:300])
                return
            checks = p["checks"] + 1
            if not self.store.project_begin_turn(
                    pid, checks, p["started_at"] or time.time()):
                # gh #72: the stop landed between the tick and this
                # launch; cancelled wins and the turn never starts.
                return
            prompt = self._project_prompt(p, checks)
            self.emit(chat_id, "user_message",
                      {"text": prompt, "source": "engine",
                       "label": "Project supervision",
                       # gh #72: this row is the project chat's turn
                       # boundary -- the fold cuts its supervision
                       # arcs here, the one machine turn that owns
                       # its chat.
                       "turn_boundary": True})
            from agentcore.loop import run_turn
            run_turn(uid, chat_id, prompt, store=self.store,
                     sandbox=self.manager, cfg=cfg,
                     emit=lambda t, pl: self.emit(chat_id, t, pl),
                     gate=lambda tool, cls, args, purpose:
                     self._project_gate(uid, chat_id, tool, cls, args,
                                        purpose, blocked))
        except Exception as exc:  # noqa: BLE001 - report every failure
            log.exception("project turn failed")
            try:
                self.emit(chat_id, "error", {"text": repr(exc)[:400]})
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                self._finish_project(row, checks, seq0, blocked)
            finally:
                self._release(chat_id)
                with self._project_lock:
                    self._project_live.discard(pid)
                self._project_sem.release()

    def _project_fail(self, p: dict, error: str) -> None:
        """A ceiling is a failure, never a completion (gh #72).

        ``done`` belongs to the verdict channel alone: a project
        that ran out of turns or budget has not finished its spec.
        """
        self.store.project_set(
            p["id"], {"status": "failed", "error": error,
                      "next_check_at": 0, "finished_at": time.time()})
        feed_post(p["user_id"], "needs_you",
                  f"Project stopped: {p['title']}", error[:200],
                  chat_id=p["chat_id"], important=True, ref_id=None)
        log.info("project %s failed: %s", p["id"], error)

    def _finish_project(self, p0: dict, checks: int, seq0: int,
                        blocked: threading.Event) -> None:
        """Classify one supervision turn into the ledger.

        The verdict line decides done/needs-input/continue; spent is
        measured from what the turn stored (assistant text plus tool
        frames), so the budget tracks work, not wall clock. A blocked
        approval always parks the project: the user has something to
        decide, and ticking again cannot decide it. A cancelled or
        failed ledger outvotes any late verdict (gh #72: stop wins).
        """
        pid = p0["id"]
        cur = self.store.project_get(pid)
        if cur is None or cur["status"] in ("cancelled", "failed",
                                            "done"):
            return
        uid, chat_id = p0["user_id"], p0["chat_id"]
        spent, final = 0, ""
        for ev in self.store.events_after(chat_id, seq0):
            pl = ev["payload"] or {}
            if ev["type"] == "assistant_message":
                text = str(pl.get("text") or "")
                spent += len(text)
                final = text or final
            elif ev["type"] in ("tool_call", "tool_result"):
                spent += len(json.dumps(pl, default=str))
        m = _VERDICT.search(final)
        verdict = m.group(1) if m else "continue"
        now = time.time()
        report = final or cur["last_report"] or ""
        fields: dict = {"spent_chars": cur["spent_chars"] + spent,
                        "last_report": report[:500]}
        if verdict == "done":
            fields.update({"status": "done", "next_check_at": 0,
                           "finished_at": now})
            self.store.project_set(pid, fields)
            feed_post(uid, "digest", f"Project done: {cur['title']}",
                      report[:200], chat_id=chat_id, important=False)
            return
        if verdict == "needs-input" or blocked.is_set():
            fields.update({"status": "waiting", "next_check_at": 0})
            self.store.project_set(pid, fields)
            if not blocked.is_set():
                feed_post(uid, "needs_you",
                          f"Project needs you: {cur['title']}",
                          (final or cur["spec"])[:200],
                          chat_id=chat_id, important=True, ref_id=None)
            return
        fields.update({"status": "running",
                       "next_check_at": now
                       + self._project_backoff(checks)})
        self.store.project_set(pid, fields)
