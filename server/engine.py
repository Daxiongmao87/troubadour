"""Agent engine: turn submission, approval gate, cron.

One turn per chat at a time; a message sent mid-turn joins a FIFO
queue (gh #24) and runs when the running turn releases. Turns run in
threads because the agent loop is blocking (requests + docker). Event
emission lives in :mod:`server.engine_events`.
"""
import base64
import logging
import shlex
import threading
import time

from agentcore import llm_gate
from .storage.base import MAX_SETTING

from . import config
from . import research
from . import uploads
from .db import StoreError, WriteFencedError
from .engine_events import EngineEventsMixin
from .streams import ChatStreams
from .feed import feed_post
from .notify_verdict import NOTE as _NOTIFY_NOTE
from .notify_verdict import parse as _parse_notify
from .supervisor import ProjectSupervisor

log = logging.getLogger("troubadour.engine")

#: Seconds between the approval gate's looks at the turn's Stop signal
#: (audit E-2). Short enough that Stop feels immediate, long enough that
#: a parked gate costs nothing; the decision itself wakes the wait at once.
_GATE_POLL_S = 0.25


class Engine(ProjectSupervisor, EngineEventsMixin):
    def __init__(self, store, manager, hub, vault=None):
        self.store = store
        self.manager = manager
        self.hub = hub
        self.streams = ChatStreams()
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

    # -- turns --------------------------------------------------------------------

    def submit_user_message(self, user_id: int, chat_id: int, text: str,
                            source: str = "user",
                            label: str | None = None,
                            attachments: list | None = None,
                            qid: int | None = None,
                            note: str | None = None) -> None:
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
        refusal = None
        refused_queued = False
        with self._lock:
            if chat_id in self._busy:
                if qid is None:
                    self._qid += 1
                    qid = self._qid
                # #97 (Codex P2 on #110): a message arriving while the
                # fence is active is refused now, not queued -- a queued
                # message would vanish on restart with no refusal, or
                # run once the fence lifts despite being submitted during
                # the refusal window. Anything admitted just before the
                # fence was set is refused when its turn starts (_release).
                refusal = self._fence_refusal()
                if refusal is None:
                    item = {"qid": qid, "user_id": user_id,
                            "text": text, "source": source, "label": label,
                            "attachments": atts, "note": note}
                    self._queue.setdefault(chat_id, []).append(item)
                else:
                    refused_queued = True
            else:
                # #110 review (round 3): check the fence BEFORE claiming
                # the chat busy, so both admission paths refuse
                # symmetrically. The idle path used to claim busy, enter
                # the turn machinery, and only then be refused by the
                # echo-row write -- a window where the chat appeared busy
                # for a message that never ran, and an engine-sourced
                # turn (cron, heartbeat, nightly review) had already
                # opened its side effects by then. The cron watcher still
                # closes the run row (_watch_cron_run: a turn that never
                # runs reads as silent, not stuck), but the refusal now
                # happens before any of it.
                refusal = self._fence_refusal()
                if refusal is None:
                    self._busy.add(chat_id)
                    self._stops[chat_id] = threading.Event()
        if refusal is not None:
            # #110 review (CodeQL 61): no chat id in this log line -- it is
            # a user-supplied path value and CodeQL flags any user-controlled
            # value in a log call. (Codex P2): mark a queued-message
            # refusal, so the client retires only that message's optimistic
            # row and leaves the running turn's busy flag and stream alone.
            # An idle-path refusal carries no queued flag: no turn is
            # running, so the client clears busy and the stream.
            log.info("queued message refused by write fence"
                     if refused_queued else "turn refused by write fence")
            try:
                self.emit_write_fenced(chat_id, refusal, qid=qid,
                                       queued=refused_queued)
            except Exception:  # the hub must not strand the chat
                log.exception("could not deliver fence refusal")
            return
        if item is not None:
            payload = {"qid": item["qid"], "text": item["text"]}
            if atts:
                payload["attachments"] = atts
            self.emit(chat_id, "queued", payload)
            return
        self._start_turn_guarded(user_id, chat_id, text, chat,
                                 source=source, label=label,
                                 attachments=atts, qid=qid, note=note)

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
        except WriteFencedError as exc:
            # #97: the echo row itself was refused; report transiently,
            # not as a stored error (same fenced append, same silent death).
            # #110 review (CodeQL 62): no chat id in this log line, as above.
            log.info("turn refused by write fence")
            try:
                self.emit_write_fenced(chat_id, exc, qid=kw.get("qid"))
            except Exception:  # the hub must not strand the chat
                log.exception("could not deliver fence refusal")
            self._release(chat_id)
        except Exception:  # noqa: BLE001 - any start failure must unclaim
            log.exception("turn failed to start")
            try:
                self.emit(chat_id, "error",
                          {"text": "That message could not be started. "
                                   "Nothing ran; send it again."})
            except WriteFencedError as exc:
                # The fence refused the error report itself: go transient.
                try:
                    self.emit_write_fenced(chat_id, exc, qid=kw.get("qid"))
                except Exception:  # the hub must not strand the chat
                    log.exception("could not deliver fence refusal")
            except Exception:  # noqa: BLE001 - the store is what failed
                pass
            self._release(chat_id)

    def _start_turn(self, user_id: int, chat_id: int, text: str,
                    chat: dict, qid: int | None = None,
                    source: str = "user", label: str | None = None,
                    attachments: list | None = None,
                    note: str | None = None) -> None:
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
        if note:
            payload["note"] = note
        elif source == "engine" and label != "Project report" and "[notify:" not in text:
            # What the model is told about ending a background turn rides
            # beside the prompt, not inside it: the stored text stays the
            # prompt (the slim row, the cron history), replay adds the note.
            payload["note"] = _NOTIFY_NOTE
        if qid is not None:
            payload["qid"] = qid
        if attachments:
            payload["attachments"] = attachments
        # #110 review, round 4: re-check the fence before the echo-row
        # emit -- the fence may have been set after the submit-time
        # check. The echo-row write would refuse anyway; this keeps the
        # refusal at the turn boundary.
        if (refusal := self._fence_refusal()) is not None:
            raise refusal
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
                               attachments, label)).start()

    def _cfg(self, user_id: int) -> dict:
        cfg = dict(self.store.settings_get(user_id))
        user = self.store.get_user(user_id)
        role = (user or {}).get("role", "member")
        own_ready = bool(cfg.get("base_url") and cfg.get("model"))
        from agentcore import account_settings
        if not own_ready and role != "owner":
            shared = self.store.owner_shared_llm()
            if shared:
                cfg["base_url"] = shared["base_url"]
                cfg["api_key"] = shared["api_key"]
                cfg["model"] = shared["model"]
                cfg["subagent_base_url"] = shared["subagent_base_url"]
                cfg["subagent_api_key"] = shared["subagent_api_key"]
                cfg["subagent_model"] = shared["subagent_model"]
                if not cfg.get("context_window"):
                    cfg["context_window"] = shared["context_window"]
                if not cfg.get("context_window_detected"):
                    cfg["context_window_detected"] = shared["context_window_detected"]
                cfg["_using_shared_llm"] = True
                cfg["_block_private_llm"] = not account_settings.can_use_private_endpoints("owner")
            else:
                cfg["_using_shared_llm"] = False
                cfg["_block_private_llm"] = not account_settings.can_use_private_endpoints(role)
        else:
            cfg["_using_shared_llm"] = False
            cfg["_block_private_llm"] = not account_settings.can_use_private_endpoints(role)
        # gh #49: the per-user budget wins; 0 falls through to the
        # host default so the operator can set a fleet-wide window
        # without touching every account.
        cfg["compact_chars"] = (int(cfg.get("compact_chars") or 0)
                                or config.COMPACT_CHARS)
        cfg["timeout"] = config.LLM_TIMEOUT_S
        cfg["sandbox_root"] = config.SANDBOX_ROOT
        cfg["subagent_max"] = config.SUBAGENT_MAX
        # Requests allowed at once, per endpoint address (0 = no limit).
        # When the subagent runs on the same address as the main model the
        # stricter positive limit applies to both.
        limits: dict = {}
        for url, n in ((cfg.get("base_url"), cfg.get("llm_concurrency")),
                       (cfg.get("subagent_base_url") or cfg.get("base_url"),
                        cfg.get("subagent_concurrency"))):
            k = str(url or "").rstrip("/")
            n = int(n or 0)
            if k:
                have = limits.get(k, 0)
                limits[k] = min(have, n) if have and n else (have or n)
        cfg["_llm_limits"] = limits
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
        cfg["loop_stall_limit"] = config.LOOP_STALL_LIMIT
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
        # web.search / web.read: offered only when this server can search
        cfg["_web"] = research if research.enabled() else None
        # gh #72: the project tools need live turn machinery (note
        # rows, stop), so the engine travels by reference like the
        # vault. Only the project handlers reach through it.
        cfg["_engine"] = self
        if getattr(self.manager, "desktop_broker", None) is not None:
            cfg["_desktop_broker"] = self.manager.desktop_broker
        return cfg

    def _resolve_window(self, user_id: int, cfg: dict) -> tuple[int, str]:
        """Context window in tokens plus the name of where it came from.

        gh #58: per-account Settings value first, then the host env
        override, then best-effort GET /models discovery (cached in
        the client; its answer is written through to Settings so the
        UI can show it), and finally the deliberately small built-in
        default. Discovery failing is a normal outcome, not an
        error: most models behind a routing gateway carry no window
        metadata at all.
        """
        win = int(cfg.get("context_window") or 0)
        if win:
            return win, "account"
        if config.CONTEXT_WINDOW:
            return int(config.CONTEXT_WINDOW), "env"
        from agentcore import client  # lazy, as with run_turn below
        try:
            caps = client.discover_capabilities(cfg) or {}
            win = int(caps.get("context_window") or 0)
            if caps.get("max_output_tokens"):
                cfg["max_output_tokens_detected"] = int(caps["max_output_tokens"])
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
                  attachments: list | None = None,
                  label: str | None = None) -> None:
        from agentcore.loop import run_turn
        cfg = self._cfg(user_id)
        cfg["_stop"] = self._stops.get(chat_id)
        # A turn the person started has the model first; everything the
        # engine starts on its own (a scheduled task, a check-in, a project
        # report) yields to it. Subagents inherit this through the cfg.
        cfg["_priority"] = "user" if source == "user" else "background"
        if not cfg["base_url"] or not cfg["model"]:
            # #110 r6: the report runs before the main try/finally.
            self._fail_turn_before_loop(
                chat_id, "set the LLM base URL and model in Settings")
            return
        if cfg.get("vision", "auto") not in (False, "off", "on"):
            # gh #6: the cheap capability probe for vision "auto". The
            # cached GET /models discovery (the same call that finds the
            # window) also says, when the endpoint publishes it, whether
            # the model takes images; the loop reads only that cache, so a
            # model known to be text-only is told it cannot see from the
            # first request instead of after a refused one.
            from agentcore import client  # lazy, as with run_turn above
            try:
                client.discover_capabilities(cfg)
            except Exception:  # noqa: BLE001 -- best-effort by contract
                pass
        try:
            self.manager.ensure(user_id)
        except Exception as exc:  # noqa: BLE001 - surface sandbox failure
            self._fail_turn_before_loop(
                chat_id, f"The sandbox could not start: {exc}"[:300])
            return
        if attachments:
            self._copy_to_sandbox(user_id, chat_id, attachments)
        seq0 = self.store.events_last_seq(chat_id)
        if source == "user":
            llm_gate.turn_begin(("chat", chat_id), cfg["base_url"])
        try:
            run_turn(user_id, chat_id, text, store=self.store,
                     sandbox=self.manager, cfg=cfg,
                     emit=lambda t, p: self.emit(chat_id, t, p),
                     gate=lambda tool, cls, args, purpose: self.gate(
                         user_id, chat_id, tool, cls, args, purpose))
            self._surface_done(user_id, chat_id, source, seq0)
            if source == "engine":
                self._after_engine_turn(user_id, chat_id, label, seq0)
        except Exception as exc:  # noqa: BLE001 - report every failure
            from agentcore import errtext
            from agentcore.client import LLMError
            if isinstance(exc, LLMError):
                # expected and actionable (endpoint down, bad key): one
                # line, no traceback (audit U-1)
                log.warning("turn failed: %s", exc)
            else:
                log.exception("turn failed")
            said = errtext.explain(exc, cfg.get("base_url"))
            # #110 review, round 8 (Codex P2): the stored error report
            # must go through the transient fallback -- a fence that
            # activated mid-turn makes the plain emit raise
            # WriteFencedError itself, so no terminal or write_fenced
            # frame ever reached the browser and the turn looked busy
            # forever (the claim still released in the finally below).
            # _emit_error_or_fenced keeps the stored report when
            # writes are allowed and falls back to the transient frame
            # when they are fenced, exactly as the pre-loop path does.
            self._emit_error_or_fenced(chat_id, said)
            if source == "engine" and not self._is_internal_chat(user_id, chat_id) \
                    and label != "Scheduled task":
                # #38 / #42: failures on internal background channels stay
                # persisted internally without flooding user chat/notifications;
                # user-visible chats get at most a deduplicated escalation.
                try:
                    self.notify_human(user_id, f"{label or 'Background task'} failed",
                                      said[:300], chat_id=chat_id,
                                      once_per_s=3600)
                except Exception:  # noqa: BLE001 - never mask the turn's own error
                    log.exception("could not tell the user about a failed turn")
        finally:
            llm_gate.turn_end(("chat", chat_id))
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
                # #110 r6: a fenced report here used to strand the chat.
                self._emit_error_or_fenced(
                    chat_id, "attachment copy to sandbox failed: "
                             f"{exc!r}"[:200])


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
        # #110 review, round 4: re-check the fence when the queued
        # message dequeues -- the echo-row write would refuse it too,
        # but this keeps the refusal marked queued and does not depend
        # on the append path. A lifted fence lets the turn run. Runs
        # before the paused branch, whose stored error would itself be
        # refused while fenced.
        refusal = self._fence_refusal()
        if refusal is not None:
            try:
                self.emit_write_fenced(chat_id, refusal, qid=nxt["qid"], queued=True)
            except Exception:  # the hub must not strand the chat
                log.exception("could not deliver fence refusal")
            return self._release(chat_id)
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
                                 attachments=nxt.get("attachments"),
                                 note=nxt.get("note"))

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

    def _is_internal_chat(self, user_id: int, chat_id: int) -> bool:
        """True when ``chat_id`` is an internal/background channel (#38)."""
        row = self.store.chat_get(user_id, chat_id)
        if not row:
            return False
        return bool(row.get("internal")) or row.get("kind") == "agent"

    def _after_engine_turn(self, user_id: int, chat_id: int,
                           label: str | None, seq0: int) -> None:
        """Decide what a finished background turn tells the person.

        The agent that did the work decides, through its ``[notify: ...]``
        line (:mod:`server.notify_verdict`), and actionable failures on
        visible chats deduplicate through ``once_per_s``. Internal background
        channels stay silent by default per #38/#42. A scheduled task's digest
        and failure cadence are owned by its run watcher, and the nightly
        review's by the nightly pass, so none of those is repeated here.
        """
        from .nightly import _digest_text
        tail = self.store.events_after(chat_id, seq0)
        title = label or "Background task"
        err = next((ev for ev in reversed(tail) if ev.get("type") == "error"),
                   None)
        if err is not None:
            # #38: a scheduled task's failure is actionable; scheduled tasks
            # run on internal channels, which _is_internal_chat already
            # silences. Don't suppress notifications for a scheduled task
            # running in a user-visible chat.
            if not self._is_internal_chat(user_id, chat_id):
                self.notify_human(
                    user_id, f"{title} failed",
                    ((err.get("payload") or {}).get("text") or "")[:300],
                    chat_id=chat_id, once_per_s=3600)
            return
        verdict, text = _parse_notify(_digest_text(tail))
        if label in ("Nightly review", "Scheduled task", "Project report") or not text:
            return
        if verdict in ("feed", "urgent"):
            self.notify_human(user_id, title, text[:200], chat_id=chat_id,
                              important=verdict == "urgent", kind="digest")

    # -- approval gate ---------------------------------------------------------------

    def gate(self, user_id: int, chat_id: int, tool: str, class_: str,
             args: dict, purpose: str) -> str | dict:
        """Wait for a decision, with ephemeral input for credential approval.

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
        # waiting on the person is not using the model: background work
        # must not stay paused behind a card nobody has answered yet
        llm_gate.turn_hold(("chat", chat_id))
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
            llm_gate.turn_resume(("chat", chat_id))
        return slot["decision"] or "deny"

    def resolve_approval(self, user_id: int, approval_id,
                         decision: str, *, secret=None) -> None:
        """Resolve an owner-scoped approval without persisting credential input."""
        approval_id = int(approval_id)
        row = self.store.approvals_get(approval_id)
        if row is None or row["user_id"] != user_id:
            raise LookupError("approval not found")
        fresh_settings = row["tool"] == "settings.set" and row["class"] == "sensitive-write"
        capture = fresh_settings and row["args"].get("capture_key")
        if fresh_settings and decision == "always":
            raise StoreError("this settings change needs one-time approval")
        if secret is not None or (capture and decision == "allow_once"):
            with self._lock:
                waiting = approval_id in self._pending
            if not capture or not waiting or decision != "allow_once":
                raise StoreError("this approval cannot accept a credential")
            if (not isinstance(secret, str) or not secret.strip()
                    or len(secret) > MAX_SETTING or secret.startswith("****")):
                raise StoreError("enter a valid API key in the approval")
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
        # gh #61: a needs_you Feed row names this approval. Decided
        # anywhere -- the Approvals tab or the chat's own card -- the row
        # is resolved too, and must stop counting as something to look
        # at. It stays in the list as history; only its unread state
        # clears. #110 review, round 9 (Codex P2): the decision and the
        # Feed seen-mark are one handoff, settled in a single transaction
        # by approvals_resolve. Two separate writes used to let a
        # fence land between them: the decision committed, the Feed
        # mark raised, and the waiting slot was never signaled -- the
        # turn stayed blocked in gate() while a retry failed with
        # "approval already resolved". Now either the whole handoff
        # commits and the slot below is signaled, or the whole write
        # is refused and the approval stays pending for a retry.
        self.store.approvals_resolve(user_id, approval_id, decision)
        # #110 review, round 9 (Codex P2): hand the committed decision
        # to the waiting slot FIRST, before any post-commit write the
        # fence can refuse. The decision is durable now; the emit and
        # the project note below both store rows, so a fence landing
        # after the commit used to raise out of here with the turn
        # still blocked in gate(). Signaling first means the turn
        # proceeds even when those ancillary writes are refused.
        with self._lock:
            slot = self._pending.pop(approval_id, None)
        if slot:
            slot["decision"] = {"secret": secret} if capture and secret else decision
            slot["event"].set()
        if row["chat_id"]:
            try:
                self.emit(row["chat_id"], "approval_resolved",
                          {"approval_id": approval_id, "decision": decision})
            except WriteFencedError:
                # Round 6/8 precedent (_emit_error_or_fenced): a
                # notification that cannot be stored while fenced is
                # delivered transiently instead of failing a decision
                # that already landed -- otherwise the caller gets a
                # 503 and a retry fails "approval already resolved".
                try:
                    self.hub.publish(
                        row["chat_id"],
                        {"id": None, "chat_id": row["chat_id"],
                         "seq": None, "type": "approval_resolved",
                         "payload": {"approval_id": approval_id,
                                     "decision": decision},
                         "created_at": time.time()})
                except Exception:  # noqa: BLE001 - the hub must not
                    # strand a landed decision
                    log.exception("could not deliver approval_resolved")
        if proj is not None:
            try:
                self._tell_project(proj, row, decision)
            except WriteFencedError as exc:
                # Same: the grant/decision is durable, and a fenced
                # project note must not fail the call. The project
                # re-checks on its own schedule and sees the grant
                # (or re-gates on a denial), so this is a delay, not
                # a loss.
                log.warning("approval %s: project note fenced (%s)",
                            approval_id, exc)

    # -- cron loop ---------------------------------------------------------------------

    def fire_cron(self, uid, cron, triggered_by="scheduler"):
        """Fire one cron occurrence: recorded, engine-sourced, watched.

        gh #69 run history: the cron_runs row opens 'running' and
        the watcher thread closes it with what actually happened.
        Returns the assistant chat the turn runs in.
        """
        chat_id = (self.store.internal_channel(uid, "Scheduled tasks")
                   if hasattr(self.store, "internal_channel")
                   else self.store.assistant_chat(uid))
        # gh #53: the digest may only carry what this cron turn
        # stores - capture the tip before submitting.
        seq0 = self.store.events_last_seq(chat_id)
        run_id = self.store.cron_run_start(cron["id"], uid, triggered_by)
        settings = self.store.settings_get(uid)
        if not settings.get("base_url") or not settings.get("model"):
            # gh #12: no model, no turn. Submitting anyway wrote the same
            # error into the chat every hour for days; this is one outcome.
            self.store.cron_run_finish(run_id, "misconfigured")
            self._cron_outcome(uid, cron, "misconfigured")
            return chat_id
        try:
            self.submit_user_message(uid, chat_id, cron["prompt"],
                                     source="engine",
                                     label="Scheduled task")
        except Exception:  # noqa: BLE001 - gh #90: a submit that raises
            # must not leave the run row 'running' forever (no watcher
            # was started); the turn never ran, so this is a task error.
            log.exception("cron submit failed")
            try:
                self.store.cron_run_finish(run_id, "error")
                self._cron_outcome(uid, cron, "error")
            except Exception:  # noqa: BLE001 - never mask the submit failure
                log.exception("could not close failed cron run")
            return chat_id
        threading.Thread(target=self._watch_cron_run,
                         args=(uid, chat_id, seq0, run_id, cron),
                         daemon=True).start()
        return chat_id

    _CRON_WHY = {"misconfigured": "this account has no model set (Settings)",
                 "timeout": "its turn was still running when its time ran out",
                 "error": "its turn ended in an error"}

    @staticmethod
    def _cron_name(cron):
        """The task's name for a notification: its prompt's first line,
        cut at a word boundary (gh #90: never truncated mid-word)."""
        prompt = " ".join(str(cron.get("prompt") or "").split())
        if len(prompt) <= 80:
            return prompt
        cut = prompt[:80].rsplit(" ", 1)[0]
        return (cut or prompt[:80]) + "…"

    def _cron_outcome(self, uid, cron, status, detail=None):
        """gh #12: record a run's outcome on the task (backoff, auto-off) and
        tell its owner once on the first failure and once when it turns off.

        gh #90: 'unreachable' is recorded and backed off but never
        notified — the endpoint is down, not the task, and there is
        nothing for the owner to fix. ``detail`` is the last error text,
        carried into the notification so the owner can see what failed.
        """
        if cron is None:
            return
        r = self.store.cron_outcome(cron["id"], status, limit=config.CRON_FAIL_LIMIT,
                                    backoff_max=config.CRON_BACKOFF_MAX_S)
        if not r:
            return
        if status == "unreachable":
            return
        if status not in self._CRON_WHY:
            return
        name = self._cron_name(cron)
        why = self._CRON_WHY[status]
        err = f" Last error: {detail[:200]}" if detail else ""
        if r["disabled"]:
            self.notify_human(uid, "Scheduled task turned off",
                              f"\u201c{name}\u201d (task #{cron['id']}) failed {r['failures']} times in a row "
                              f"({why}).{err} It is off now. Turn it back on in Settings "
                              "under Scheduled once that is fixed.")
        elif r["failures"] == 1:
            self.notify_human(uid, "Scheduled task failed",
                              f"\u201c{name}\u201d (task #{cron['id']}) failed ({why}).{err} It will try again, "
                              "waiting longer after each failure, and turns itself off "
                              f"after {config.CRON_FAIL_LIMIT} failures in a row.")

    def _watch_cron_run(self, uid, chat_id, seq0, run_id, cron=None):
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
            self._cron_outcome(uid, cron, "timeout")
            return
        evs = self.store.events_after(chat_id, seq0)
        errs = [e for e in evs if e.get("type") == "error"]
        if errs:
            # gh #90: an endpoint-down turn is 'unreachable', not a task
            # failure — it backs off without counting toward the fail
            # limit. Any other error carries its text into the notice.
            from agentcore import errtext
            text = str((errs[0].get("payload") or {}).get("text") or "")
            if errtext.is_endpoint_down(text):
                self.store.cron_run_finish(run_id, "unreachable")
                self._cron_outcome(uid, cron, "unreachable")
                return
            self.store.cron_run_finish(run_id, "error")
            self._cron_outcome(uid, cron, "error", detail=text)
            return
        from .nightly import _digest_text
        verdict, text = _parse_notify(_digest_text(evs))
        if not text:
            self.store.cron_run_finish(run_id, "silent")
            self._cron_outcome(uid, cron, "silent")
            return
        self.store.cron_run_finish(run_id, "ok")
        self._cron_outcome(uid, cron, "ok")
        if verdict not in ("feed", "urgent"):
            return                     # #38: routine cron stays silent unless explicitly escalated
        feed_post(uid, "digest", "Cron summary", text[:200],
                  chat_id=chat_id, important=verdict == "urgent")

    def cron_loop(self, stop: threading.Event) -> None:
        while not stop.wait(config.CRON_TICK_S):
            if not config.CRON_ENABLED:
                continue
            try:
                # gh #90: close run rows whose watcher died with an old
                # process (a daemon thread cannot finish them), so no run
                # stays 'running' forever. A row is only stale once its
                # watcher would have finished: CRON_WAIT_S plus grace.
                # Duck-typed like internal_channel: minimal stores (the
                # scripted fake in tests/test_cron_audit.py) need not
                # implement the sweep.
                sweep = getattr(self.store, "cron_runs_close_stale", None)
                if sweep is not None:
                    sweep(config.CRON_WAIT_S + 300)
                for cron in self.store.crons_due(time.time()):
                    # gh #39: a paused user's due occurrence is skipped
                    # (next_run still advances, so unpausing does not
                    # replay a backlog of missed runs at once).
                    self.store.cron_mark_run(cron["id"], cron["cron"])
                    if cron.get("once"):
                        # gh #11: a one-off fires this once (also when it
                        # came due while the server was down), then is off
                        self.store.cron_update(cron["user_id"], cron["id"],
                                               active=False)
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
