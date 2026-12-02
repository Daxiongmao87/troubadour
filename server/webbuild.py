"""The web UI's build id: one short hash of the exact contents of ``web/``.

Standard library only, so the Android build script can compute it on a host
that has not installed the server's dependencies, and get exactly the id the
running server reports (server/android.py). An app built from one ``web/`` and
a server serving another disagree on this id, and that disagreement is how
the app knows its bundled UI is out of date.

    python3 -m server.webbuild [DIR]
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
_cache: dict = {}


def web_build(directory: Path | str = WEB_DIR) -> str:
    """A 16-hex-digit id of every file under ``directory``.

    Each file contributes its relative path and its bytes, in sorted order,
    so the id changes when any file changes and never otherwise. Cached on
    (file count, newest mtime) because a live ``web/`` may be edited
    without a restart.
    """
    root = Path(directory)
    files = sorted(p for p in root.rglob("*") if p.is_file())
    key = (str(root), len(files),
           max((p.stat().st_mtime_ns for p in files), default=0))
    if _cache.get("key") == key:
        return _cache["id"]
    h = hashlib.sha256()
    for p in files:
        h.update(p.relative_to(root).as_posix().encode() + b"\0")
        h.update(p.read_bytes() + b"\0")
    _cache.update(key=key, id=h.hexdigest()[:16])
    return _cache["id"]


if __name__ == "__main__":
    print(web_build(sys.argv[1] if len(sys.argv) > 1 else WEB_DIR))
