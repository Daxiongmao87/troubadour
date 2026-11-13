"""Agent engine: turn submission, event emission, approval gate, cron.

One turn per chat at a time; turns run in threads because the agent
loop is blocking (requests + docker). Events append to the Store and
fan out through the hub.
"""
import logging
import threading
import time

from . import config

log = logging.getLogger("troubadour.engine")


class Engine:
    def __init__(self, store, manager, hub):
        self.store = store
        self.manager = manager
        self.hub = hub
        self._pending: dict[int, dict] = {}
        self._busy: set[int] = set()
        self._stops: dict[int, threading.Event] = {}
        self._lock = threading.Lock()

    # -- events -----------------------------------------------------------------

    def emit(self, chat_id: int, type: str, payload: dict) -> dict:
        if type == "assistant_delta":
            # gh #23: UI-only token frame. Never stored — one row per
            # chunk would flood the log and every replay; the final
            # assistant_message row carries the authoritative text.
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

    def submit_user_message(self, user_id: int, chat_id: int,
                            text: str) -> None:
        text = (text or "").strip()
        chat = self.store.chat_get(user_id, chat_id)
        if not text or chat is None:
            return
        self.emit(chat_id, "user_message", {"text": text})
        if chat["title"] == "New chat":
            first = " ".join(text.splitlines()[0].split())[:48].strip()
            if first:
                self.store.chat_set_title_if_default(user_id, chat_id, first)
        with self._lock:
            if chat_id in self._busy:
                self.emit(chat_id, "error",
                          {"text": "a turn is already running in this chat"})
                return
            self._busy.add(chat_id)
            self._stops[chat_id] = threading.Event()
        threading.Thread(target=self._run_turn, daemon=True,
                         args=(user_id, chat_id, text)).start()

    def _cfg(self, user_id: int) -> dict:
        cfg = dict(self.store.settings_get(user_id))
        cfg["timeout"] = config.LLM_TIMEOUT_S
        cfg["sandbox_root"] = config.SANDBOX_ROOT
        cfg["subagent_max"] = config.SUBAGENT_MAX
        return cfg

    def _run_turn(self, user_id: int, chat_id: int, text: str) -> None:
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
        try:
            run_turn(user_id, chat_id, text, store=self.store,
                     sandbox=self.manager, cfg=cfg,
                     emit=lambda t, p: self.emit(chat_id, t, p),
                     gate=lambda tool, cls, args, purpose: self.gate(
                         user_id, chat_id, tool, cls, args, purpose))
        except Exception as exc:  # noqa: BLE001 - report every failure
            log.exception("turn failed")
            self.emit(chat_id, "error", {"text": repr(exc)[:400]})
        finally:
            self._release(chat_id)

    def _release(self, chat_id: int) -> None:
        with self._lock:
            self._busy.discard(chat_id)
            self._stops.pop(chat_id, None)

    def stop(self, user_id: int, chat_id: int) -> bool:
        """Signal a running turn to halt; True if one was running."""
        if self.store.chat_get(user_id, chat_id) is None:
            return False
        with self._lock:
            ev = self._stops.get(chat_id)
            running = chat_id in self._busy
        if ev and running:
            ev.set()
        return bool(ev and running)

    def is_busy(self, chat_id: int) -> bool:
        with self._lock:
            return chat_id in self._busy

    # -- approval gate ---------------------------------------------------------------

    def gate(self, user_id: int, chat_id: int, tool: str, class_: str,
             args: dict, purpose: str) -> str:
        """Blocking approval request; returns allow_once|always|deny."""
        approval_id = self.store.approvals_create(
            user_id, chat_id, tool, class_, args, purpose)
        ev = threading.Event()
        with self._lock:
            self._pending[approval_id] = {"event": ev, "decision": None}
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
        with self._lock:
            slot = self._pending.pop(approval_id, None)
        if row["chat_id"]:
            self.emit(row["chat_id"], "approval_resolved",
                      {"approval_id": approval_id, "decision": decision})
        if slot:
            slot["decision"] = decision
            slot["event"].set()

    # -- cron loop ---------------------------------------------------------------------

    def cron_loop(self, stop: threading.Event) -> None:
        while not stop.wait(config.CRON_TICK_S):
            if not config.CRON_ENABLED:
                continue
            try:
                for cron in self.store.crons_due(time.time()):
                    chat_id = self.store.ensure_main_chat(cron["user_id"])
                    self.store.cron_mark_run(cron["id"], cron["cron"])
                    self.submit_user_message(cron["user_id"], chat_id,
                                             cron["prompt"])
            except Exception:  # noqa: BLE001 - loop must not die
                log.exception("cron pass failed")
