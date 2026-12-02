"""Event fan-out: per-chat subscriber queues (hub), no deps inside."""
import asyncio


class Hub:
    """Per-chat fan-out of event rows to connected websockets."""

    def __init__(self):
        self._loop = None
        self._subs: dict[int, set[asyncio.Queue]] = {}

    def bind_loop(self, loop):
        self._loop = loop

    def subscribe(self, chat_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subs.setdefault(chat_id, set()).add(q)
        return q

    def unsubscribe(self, chat_id: int, q: asyncio.Queue) -> None:
        self._subs.get(chat_id, set()).discard(q)

    def count(self, chat_id: int) -> int:
        """Live subscriber count for a chat (gh #43 absence signal: a
        turn finishing with zero subscribers finished unseen)."""
        return len(self._subs.get(chat_id, ()))

    def publish(self, chat_id: int, row: dict) -> None:
        """Thread-safe: agent worker threads call this via the engine."""
        for q in list(self._subs.get(chat_id, ())):
            if self._loop is not None:
                self._loop.call_soon_threadsafe(q.put_nowait, row)
