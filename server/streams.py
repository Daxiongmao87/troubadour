"""Bounded transient chat snapshots used by new and reconnecting sockets."""

import threading

DELTA_TYPES = {"assistant_delta", "block_delta"}
BLOCK_TYPES = DELTA_TYPES | {"block_start", "block_end"}
_STREAM_MAX = 65536


class ChatStreams:
    """Keep a per-chat view of unfinished blocks outside the event log."""

    def __init__(self):
        self._lock = threading.Lock()
        self._revision = 0
        self._chats = {}

    def frame(self, chat_id, kind, payload):
        """Record a transient frame and stamp it for snapshot deduplication."""
        with self._lock:
            self._revision += 1
            payload = {**payload, "revision": self._revision}
            block_id = payload.get("block_id")
            if block_id is None:
                return payload
            blocks = self._chats.setdefault(chat_id, {})
            if kind == "block_start":
                blocks[block_id] = {**payload, "text": ""}
            elif block_id in blocks:
                block = blocks[block_id]
                if kind in DELTA_TYPES:
                    text = block["text"] + payload["text"]
                    block["text"] = text[:_STREAM_MAX]
                    block["truncated"] = block.get("truncated") or len(text) > _STREAM_MAX
                elif payload.get("discard"):
                    blocks.pop(block_id)
                else:
                    block.update(payload, ended=True)
            return payload

    def settled(self, chat_id, payload, terminal=False):
        """A persisted row owns its rendered block after this call."""
        with self._lock:
            if terminal:
                self._chats.pop(chat_id, None)
            else:
                blocks = self._chats.get(chat_id, {})
                blocks.pop(payload.get("block_id"), None)

    def snapshot(self, chat_id):
        """Return an independent snapshot valid through the given revision."""
        with self._lock:
            return {"revision": self._revision,
                    "blocks": [dict(block) for block in self._chats.get(chat_id, {}).values()]}
