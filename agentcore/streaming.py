"""Block-keyed streaming for one provider response."""

import time
import uuid

from .openui_stream import Projection

# Coalesce the tiny chunks providers emit without waiting to paint the first one.
_FRAME_CHARS = 12
_FRAME_S = 0.17


class StreamRound:
    """Emit provisional blocks and keep the data needed to finalize them."""

    def __init__(self, emit, stop_check):
        self.emit = emit
        self.stop_check = stop_check
        self.blocks = {}
        self.projection = Projection()

    def _append(self, key, kind, text, name=None):
        self.stop_check()
        now = time.monotonic()
        block = self.blocks.get(key)
        if not block:
            block = self.blocks[key] = {
                "block_id": uuid.uuid4().hex, "kind": kind, "name": name,
                "text": "", "pending": "", "started": now, "last": now,
                "flushed": None,
            }
            self.emit("block_start", self._id(block, started_at=time.time(), name=name))
        block["text"] += text
        block["pending"] += text
        block["last"] = now
        flushed = block["flushed"]
        if flushed is None or len(block["pending"]) >= _FRAME_CHARS or now - flushed >= _FRAME_S:
            self._flush(block, now)

    @staticmethod
    def _id(block, **fields):
        return {"block_id": block["block_id"], "kind": block["kind"], **fields}

    def _flush(self, block, now):
        if block["pending"]:
            payload = self._id(block, text=block["pending"])
            if block["kind"] == "text":
                views = self.projection.update(block["pending"])
                if views:
                    payload["openui"] = views
            if block["kind"] == "thinking":
                payload["channel"] = "reasoning"
            self.emit("block_delta" if block["kind"] == "tool" else "assistant_delta", payload)
            block["pending"] = ""
            block["flushed"] = now

    def __call__(self, piece, channel="content"):
        """Stream provider text or reasoning, in separately rendered blocks."""
        kind = "thinking" if channel == "reasoning" else "text"
        self._append(kind, kind, piece)

    def tool_delta(self, index, name, arguments):
        """Show a tool shaping up before approval or execution."""
        # A question can span many fragments. Only the sanitized final
        # call can be displayed. An unnamed fragment cannot be classified.
        if not name or name in ("card.emit", "project.ask_manager"):
            self.stop_check()
        else:
            self._append(index, "tool", arguments, name)

    def id(self, key):
        """Return the provisional block id to reconcile with a stored event."""
        return self.blocks.get(key, {}).get("block_id")

    def text(self, key):
        """Return accumulated text for final stats and stopped replies."""
        return self.blocks.get(key, {}).get("text", "")

    def stats(self, key):
        """The observed interval and word count of a streamed block."""
        block = self.blocks.get(key)
        if not block:
            return {}
        return {"ms": int((block["last"] - block["started"]) * 1000),
                "words": len(block["text"].split())}

    def end(self, *, discard=False):
        """Flush the last fragments, or discard the whole failed attempt."""
        for key, block in self.blocks.items():
            if not discard:
                self._flush(block, time.monotonic())
            payload = self._id(block, discard=discard, **self.stats(key))
            if not discard and block["kind"] == "text":
                views = self.projection.update("", final=True)
                if views:
                    payload["openui"] = views
            self.emit("block_end", payload)
