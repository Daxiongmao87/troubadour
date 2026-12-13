"""Read a sandbox frame and replace the model's previous image slot."""
import base64
import os
import shlex
import tempfile

from . import vision


def _attach_image(messages, sandbox, user_id, path, label, idx=None,
                  emit=None, user_sees: bool = False, kind="desktop frame",
                  caption=None):
    """Append the image at ``path`` as a vision part, text first;
    replace the previously attached image so only the newest survives.
    The text part carries harness provenance (gh #19): the image is
    auto-attached by the harness, never user input; ``user_sees``
    (gh #5) says whether the user sees this exact frame in their UI.

    gh #77: the bytes go through :func:`agentcore.vision.data_url`
    (gh #45 <=1024px JPEG q85). gh #64: one slot for every
    harness-attached image -- a desktop frame and a sandbox file read
    share ``idx``, so three reads leave a single ``image_url`` part.
    Only run_turn can confirm that the model accepted the image.
    A later tool can replace the slot before the request goes out.

    A file that is gone degrades LOUDLY through ``emit``: a silent
    ``return idx`` read to the agent as an unchanged screen."""
    name = path.rsplit("/", 1)[-1]
    lost = kind.rsplit(" ", 1)[-1]
    res = sandbox.run(user_id, f"base64 -w0 {shlex.quote(path)}")
    b64 = (res.get("out") or "").strip()
    if res.get("rc") != 0 or not b64:
        if emit is not None:
            emit("status", {"text": f"{kind} {name} could not be read — "
                                    f"the model got no {lost} this round"})
        return idx
    tmp = None
    try:
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp.write(base64.b64decode(b64))
        tmp.close()
        url = vision.data_url(tmp.name)
    except Exception:                               # noqa: BLE001
        if emit is not None:
            emit("status", {"text": f"{kind} {name} could not be "
                                    "encoded — sent without it"})
        return idx
    finally:
        if tmp is not None:
            os.unlink(tmp.name)
    if idx is not None:
        messages[idx] = {"role": "user",
                         "content": f"[prior harness-attached {lost}]"}
    if caption is None:
        seen = ("the user sees this same frame in their UI" if user_sees else
                "the user does not see this frame in their UI; it is "
                "attached for the model only")
        caption = (f"[harness auto-attached sandbox desktop frame: {label}]"
                   f" — not user input; {seen}")
    messages.append({"role": "user", "content": [{"type": "text", "text": caption},
        {"type": "image_url", "image_url": {"url": url}}]})
    return len(messages) - 1
