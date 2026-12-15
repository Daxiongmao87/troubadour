"""Current-chat attachment discovery and single-round image recovery."""
import json

from . import vision
from .context import _image_tokens
from .fold import _img_window, _is_image


class Photo(dict):
    """Keep the source id on the Python object, outside the wire JSON."""

    def __init__(self, aid, url):
        super().__init__(type="image_url", image_url={"url": url})
        self.aid = aid


def photos(messages):
    for message in messages:
        parts = message.get("content")
        if isinstance(parts, list) and any(isinstance(p, Photo) for p in parts):
            yield message


def execute(store, uid, cid, name, args, cfg):
    rows = store.chat_attachments(uid, cid)
    if name == "chat.attachments":
        active = {part.aid for m in photos(cfg.get("_messages", ()))
                  for part in m["content"] if isinstance(part, Photo)}
        return True, json.dumps([dict(r, in_window=r["id"] in active) for r in rows])
    aid = args.get("id")
    row = next((r for r in rows if type(aid) is int and r["id"] == aid), None)
    if row is None:
        return False, "Attachment not found in this chat"
    label = f"Attachment {aid} ({row['name']})"
    if not _is_image(row):
        return False, f"{label} is not a supported picture"
    if not cfg.get("_can_see"):
        return False, f"{label} not sent because vision is off"
    try:
        stored = store.attachment_get(aid)
        if not stored or stored["user_id"] != uid:
            return False, "Attachment not found in this chat"
        url = vision.data_url(store.attachment_abs_path(stored))
    except Exception:
        return False, f"{label} could not be read or decoded — sent without it"
    cfg["_recovered"] = Photo(aid, url)
    return True, f"{label} re-sent (estimated {_image_tokens(cfg)} image tokens per request)"


def attach(messages, photo, idx):
    """Replace the shared frame and charge this round as a picture turn."""
    if idx is not None:
        messages[idx] = {"role": "user", "content": "[prior harness-attached image]"}
    for m in photos(messages):
        m["content"] = [p for p in m["content"] if getattr(p, "aid", None) != photo.aid]
    messages.append({"role": "user", "content": [
        {"type": "text", "text": f"[Reopened chat attachment {photo.aid}, not new input]"}, photo]})
    _, expired = _img_window(list(photos(messages)))
    for m in expired:
        m["content"] = " ".join(p.get("text", "") for p in m["content"]) + " [image not sent]"
    return len(messages) - 1


def restore(messages, previous, slot):
    # Only carry the active chat photo across a fold in this run_turn.
    # Never revive a trimmed image, desktop frame or earlier turn's slot.
    if slot is not None and 0 <= slot < len(previous):
        parts = previous[slot].get("content")
        if isinstance(parts, list):
            for part in parts:
                if isinstance(part, Photo):
                    return messages, attach(messages, part, None)
    return messages, None
