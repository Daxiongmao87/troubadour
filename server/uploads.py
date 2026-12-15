"""Upload handling for message attachments (gh #45).

``save_upload`` validates a client-supplied file against this module's own
extension allow-list, streams it into a per-user directory under
:attr:`config.UPLOAD_ROOT`, and returns the field dict that
:meth:`server.db.Store.attachment_add` persists. The stored mime type is
never trusted from the client; it comes from :data:`UPLOAD_KINDS`.
"""
import base64
import os
import time
from pathlib import Path

from . import config

#: Per-file cap in bytes from the env-tunable MB value; 0 = no cap.
_MAX_BYTES = config.MAX_UPLOAD_MB * 1024 * 1024
#: The per-file cap in bytes, for callers outside the upload stream (the
#: agent's artifact.save from a sandbox file).
MAX_BYTES = _MAX_BYTES

#: Stream chunk size: one MiB at a time, matching the cap check granularity.
_CHUNK = 1 << 20

#: Crockford base32 alphabet: no ambiguous 0/O/1/I, so ids are unambiguous
#: by eye and safe in URLs, paths, and filenames.
_CFK = "0123456789abcdefghjkmnpqrstvwxyz"

#: Allowed upload extensions mapped to the *stored* mime type. The mime a
#: client sends on the request is ignored; the extension is authoritative.
UPLOAD_KINDS = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
    ".zip": "application/zip",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
}


class UploadError(Exception):
    """Raised when an upload is rejected before it is stored.

    The message is intended for the client: it is safe to surface in the
    route's ``400`` response and never reveals server paths beyond the
    rejected file's extension.
    """


def _b32(num: int, chars: int) -> str:
    """Encode ``num`` (a non-negative int) as ``chars`` Crockford chars.

    ``num`` is treated as a big-endian field: the leftmost char carries the
    highest 5 bits. Callers pass a mask-sized value so high bits are zero.
    """
    return "".join(_CFK[(num >> (5 * i)) & 0x1F]
                   for i in range(chars - 1, -1, -1))


def ulid() -> str:
    """Return a 26-char ULID: 10 timestamp chars + 16 random chars.

    Layout follows the ULID spec: 48 bits of millisecond time, big-endian,
    followed by 80 random bits (10 bytes from :func:`os.urandom`), each
    field encoded Crockford base32. The time prefix keeps ids roughly
    creation-ordered; randomness breaks collisions across that prefix.
    """
    ts = int(time.time() * 1000) & 0xFFFFFFFFFFFF  # 48-bit ms timestamp
    rand = int.from_bytes(os.urandom(10), "big")   # 80 random bits
    return _b32(ts, 10) + _b32(rand, 16)


def sanitize_name(raw: str) -> str:
    """Collapse a client filename to a safe basename, capped at 120 chars.

    Strips any directory separators via :func:`os.path.basename`, removes
    control characters, and truncates. A non-empty fallback keeps the name
    usable when the client sends nothing.
    """
    base = os.path.basename((raw or "").strip())
    cleaned = "".join(ch for ch in base if 0x20 <= ord(ch) < 0x7F)
    return (cleaned[:120] or "upload")


def save_upload(user_id: int, filename: str, stream) -> dict:
    """Validate and stream ``stream`` into the uploads tree.

    ``filename`` is the client-supplied name; only its extension
    decides acceptance, and the stored mime comes from
    :data:`UPLOAD_KINDS`, never from the request. ``stream`` is a
    synchronous binary file object -- FastAPI callers pass
    ``UploadFile.file``, whose ``read`` does not need an event loop.
    The body is read in one-MiB chunks and, the instant the running
    byte count exceeds the MB cap, the destination is deleted and
    :class:`UploadError` is raised so no partial body is ever stored.
    """
    filename = sanitize_name(filename or "")
    ext = os.path.splitext(filename)[1].lower()
    if ext not in UPLOAD_KINDS:
        bad = ext or "unknown"
        raise UploadError(f"cannot upload files of type '{bad}'")
    mime = UPLOAD_KINDS[ext]

    user_dir = Path(config.UPLOAD_ROOT) / str(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    dest = user_dir / ulid()

    total = 0
    # Only remove a file we created. A collision must never truncate
    # another attachment, even if the incoming stream later fails.
    out = dest.open("xb")
    try:
        with out:
            while True:
                chunk = stream.read(_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if _MAX_BYTES and total > _MAX_BYTES:
                    raise UploadError(
                        f"file exceeds the {config.MAX_UPLOAD_MB} MB cap")
                out.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise

    return {
        "user_id": user_id,
        "name": filename,
        "mime": mime,
        "size": total,
        "path": f"{user_id}/{dest.name}",
    }


_MEDIA_FORMATS = {
    "audio/wav": "wav",
    "audio/ogg": "ogg",
    "audio/mpeg": "mp3",
    "video/webm": "matroska,webm",
    "video/mp4": "mov,mp4,m4a,3gp,3g2,mj2",
}


def _validate_media(store, user_id, manager, meta):
    """Decode the selected tracks to a null sink inside the owner's sandbox."""
    formats = _MEDIA_FORMATS.get(meta["mime"])
    if not formats:
        return
    if manager is None or store.paused(user_id):
        raise UploadError("Resume the sandbox to check this media file.")
    # Only constants enter the command. No paths, client MIME or filenames.
    select = "-map 0:a:0" if meta["mime"].startswith("audio/") else ""
    command = ("set -o pipefail; base64 -d | ffmpeg -nostdin -v error -xerror "
               f"-protocol_whitelist pipe -format_whitelist {formats} -i pipe:0 "
               f"{select} -progress pipe:1 -nostats -f null -")
    try:
        manager.ensure(user_id)
        data = (Path(config.UPLOAD_ROOT) / meta["path"]).read_bytes()
        result = manager.run(user_id, command, stdin=base64.b64encode(data).decode("ascii"))
    except (RuntimeError, OSError) as exc:
        raise UploadError("Could not check media in the sandbox. Try again.") from exc
    lines = result.get("out", "").splitlines()
    times = [line.partition("=")[2] for line in lines if line.startswith("out_time_us=")]
    if (result.get("rc") != 0 or not lines or lines[-1] != "progress=end"
            or not times or not times[-1].isdecimal() or int(times[-1]) <= 0):
        raise UploadError("Cannot decode media. Check the file and its extension.")
    if config.MAX_MEDIA_SECONDS and int(times[-1]) > config.MAX_MEDIA_SECONDS * 1_000_000:
        raise UploadError(f"Media exceeds the {config.MAX_MEDIA_SECONDS} second limit.")


def save_attachment(store, user_id, chat_id, filename, stream, *, manager=None):
    """Keep the original only if its attachment row commits."""
    meta = save_upload(user_id, filename, stream)
    try:
        _validate_media(store, user_id, manager, meta)
        return store.attachment_add(user_id, chat_id, meta["name"],
                                    meta["mime"], meta["size"], meta["path"])
    except BaseException:
        (Path(config.UPLOAD_ROOT) / meta["path"]).unlink(missing_ok=True)
        raise
