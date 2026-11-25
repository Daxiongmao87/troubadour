"""Agent engine: turn submission, event emission, approval gate, cron.

One turn per chat at a time; a message sent mid-turn joins a FIFO
queue (gh #24) and runs when the running turn releases. Turns run in
threads because the agent loop is blocking (requests + docker). Events
append to the Store and fan out through the hub.
"""
import base64
import logging
import shlex
import threading
import time

from . import config
from . import uploads
from .feed import feed_post

log = logging.getLogger("troubadour.engine")

# UI-only event frames: published live, never stored (gh #23, #24).
_TRANSIENT = {"assistant_delta", "queued", "unqueued"}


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
        self._start_turn(user_id, chat_id, text, chat, source=source,
                         label=label, attachments=atts, qid=qid)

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
                      {"text": f"sandbox failed: {exc!r}"[:300]})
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
            log.exception("turn failed")
            self.emit(chat_id, "error", {"text": repr(exc)[:400]})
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
        self._start_turn(nxt["user_id"], chat_id, nxt["text"], chat,
                         qid=nxt["qid"], source=nxt.get("source", "user"),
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
        """Blocking approval request; returns allow_once|always|deny."""
        approval_id = self.store.approvals_create(
            user_id, chat_id, tool, class_, args, purpose)
        ev = threading.Event()
        with self._lock:
            self._pending[approval_id] = {"event": ev, "decision": None}
        feed_post(user_id, "needs_you",
                  f"Approval needed: {tool}", purpose, chat_id=chat_id,
                  important=True, ref_id=approval_id)
        self.emit(chat_id, "approval_request",
                  {"approval_id": approval_id, "tool": tool,
                   "class": class_, "args": args, "purpose": purpose})
        ev.wait()
        with self._lock:
            return self._pending.pop(approval_id, {}).get(
                "decision") or "deny"

    def resolve_approval(self, user_id: int, approval_id,
                         decision: str) -> None:
        approval_id = int(approval_id)
        row = self.store.approvals_get(approval_id)
        if row is None or row["user_id"] != user_id:
            raise LookupError("approval not found")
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
        """Always-on startup pass: ensure() every account's sandbox.

        Sequential, one account at a time. A failure is logged and
        skipped so one broken account cannot stop the pass; paused
        users are left stopped.
        """
        for uid in self.store.user_ids():
            if self.store.paused(uid):
                continue
            try:
                self.manager.ensure(uid)
            except Exception:  # noqa: BLE001 - per-account isolation
                log.exception("warm start failed for user %s", uid)
