"""Owner-scoped workspace file existence probe and sandboxed preview route.

Chat transcripts often mention files the agent generated inside the user's
sandbox workspace (e.g. ``/home/guest/workspace/report.html`` or
``workspace/artifacts/chart.png``). This router lets the UI verify which
referenced paths actually exist for the signed-in account and serve them
for either in-app preview (strictly sandboxed) or download.

Security invariants:
- Every route requires an authenticated session cookie (``user_from_request``).
- Every path is jailed to ``<SANDBOX_ROOT>/<user_id>/config/workspace`` after
  resolving symlinks (``resolved.is_relative_to(base)``).
- Missing, non-file, or out-of-jail paths are silently omitted by ``/resolve``
  and return 404 from ``/raw`` (no filesystem oracle).
- HTML and SVG inline previews always carry an opaque-origin sandbox CSP with
  zero script execution (``HTML_PREVIEW_CSP``).
"""
from __future__ import annotations

import mimetypes
import re
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

from . import config, security
from .auth import user_from_request

router = APIRouter(prefix="/api/files")

MAX_PATHS_PER_RESOLVE = 24
MAX_PATH_LEN = 512
MAX_SERVE_BYTES = 100 * 1024 * 1024  # 100 MiB

_ABS_PATH_RE = re.compile(
    r"(?:/home/guest/workspace/|/config/workspace/|/workspace/)[^\s\"'`<>()\[\]{}|;,]+"
)
_REL_PATH_RE = re.compile(
    r"(?:^|[\s(`\"'\[])(?:\./)?((?:workspace|artifacts)/[^\s\"'`<>()\[\]{}|;,]+)"
)
_TRAIL_PUNCT = ".,;:!?)'\"`>]"
#: gh #47: the http(s) links the chat renders, found the way web/markdown.js
#: finds them: a Markdown link destination (to its first ")"), or a bare URL
#: up to the next space, quote, angle bracket or table pipe. Mirrors
#: ``URL_SPAN_RE`` in web/preview.js.
_URL_SPAN_RE = re.compile(
    r"\[[^\]\n]+\]\((https?://[^\s)]+)\)|https?://[^\s<>\"'`|]+", re.IGNORECASE
)
_CLOSERS = {")": "(", "]": "[", "}": "{"}


def _split_url_tail(raw: str) -> tuple[str, str]:
    """``splitUrlTail`` from web/markdown.js: peel trailing sentence
    punctuation and unbalanced closing brackets off a bare URL."""
    url, tail = raw, ""
    while url:
        ch = url[-1]
        opener = _CLOSERS.get(ch)
        if ch in ".,;:!?'\"<>" or (opener and url.count(opener) < url.count(ch)):
            tail, url = ch + tail, url[:-1]
            continue
        break
    return url, tail


def _mask_url_spans(text: str) -> str:
    """Blank each URL (same length, so offsets keep their order); a Markdown
    link keeps its label (minus any URL in it), a bare URL its peeled tail."""
    def blank(m: re.Match) -> str:
        whole, dest = m.group(0), m.group(1)
        if dest is not None:
            at = len(whole) - 1 - len(dest)
            return _mask_url_spans(whole[:at]) + " " * len(dest) + ")"
        url, tail = _split_url_tail(whole)
        return " " * len(url) + tail
    return _URL_SPAN_RE.sub(blank, text)


#: Opaque-origin sandbox CSP for inline HTML and SVG previews: scripts, forms,
#: top navigation, and external fetches are blocked while inline styles and
#: data-URI assets render cleanly.
HTML_PREVIEW_CSP = (
    "sandbox; default-src 'none'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:"
)

#: Native PDF viewers in Chromium/Firefox require no ``sandbox`` directive and
#: use an internal same-origin plugin/embed; restricting to 'self' and
#: frame-ancestors 'self' keeps PDFs isolated to this origin.
PDF_PREVIEW_CSP = "default-src 'self'; object-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'self'"

_IMAGE_MIMES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "bmp": "image/bmp",
    "ico": "image/x-icon",
}
_AUDIO_MIMES = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "ogg": "audio/ogg",
    "m4a": "audio/mp4",
    "flac": "audio/flac",
    "aac": "audio/aac",
    "opus": "audio/opus",
}
_VIDEO_MIMES = {
    "mp4": "video/mp4",
    "webm": "video/webm",
    "mov": "video/quicktime",
    "ogv": "video/ogg",
}
_TEXT_EXTS = frozenset({
    "txt", "log", "py", "js", "mjs", "cjs", "ts", "tsx", "jsx", "css", "scss",
    "sh", "bash", "zsh", "yaml", "yml", "toml", "xml", "sql", "ini", "cfg",
    "conf", "c", "h", "cpp", "hpp", "rs", "go", "java", "rb", "php", "diff",
    "patch", "tex", "r", "lua", "swift", "kt", "dockerfile", "gitignore",
    "env", "properties",
})

_PREFIXES = (
    "/home/guest/workspace/",
    "/config/workspace/",
    "/workspace/",
    "workspace/",
    "./workspace/",
)


def _workspace_base(user_id: int) -> Path:
    return (Path(config.SANDBOX_ROOT) / str(user_id) / "config" / "workspace").resolve()


def _normalize_workspace_rel(raw_path: str) -> str | None:
    if not isinstance(raw_path, str):
        return None
    s = raw_path.strip().strip("`'\"")
    if not s or len(s) > MAX_PATH_LEN or "\x00" in s:
        return None
    low = s.lower()
    if low.startswith(("http://", "https://", "file://", "data:", "javascript:")):
        return None
    rel = None
    for prefix in _PREFIXES:
        if s.startswith(prefix):
            rel = s[len(prefix):]
            break
    if rel is None:
        if s.startswith("artifacts/"):
            rel = s
        elif s.startswith("./artifacts/"):
            rel = s[2:]
        else:
            return None
    rel = rel.lstrip("/")
    if not rel or rel.endswith("/"):
        return None
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return "/".join(parts)


def resolve_user_file(user_id: int, raw_path: str) -> tuple[Path, str] | None:
    """Resolve ``raw_path`` inside the user's sandbox workspace, or None."""
    rel = _normalize_workspace_rel(raw_path)
    if not rel:
        return None
    base = _workspace_base(user_id)
    if not base.is_dir():
        return None
    try:
        resolved = (base / rel).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(base) or not resolved.is_file():
        return None
    try:
        st = resolved.stat()
    except OSError:
        return None
    if st.st_size > MAX_SERVE_BYTES:
        return None
    canonical = "workspace/" + resolved.relative_to(base).as_posix()
    return resolved, canonical


def classify_file(path: Path) -> tuple[str, str]:
    """Return ``(mime, preview_kind)`` for ``path``."""
    ext = path.suffix.lstrip(".").lower()
    if ext in _IMAGE_MIMES:
        return _IMAGE_MIMES[ext], "image"
    if ext == "svg":
        return "image/svg+xml", "svg"
    if ext in ("html", "htm"):
        return "text/html; charset=utf-8", "html"
    if ext == "pdf":
        return "application/pdf", "pdf"
    if ext in _AUDIO_MIMES:
        return _AUDIO_MIMES[ext], "audio"
    if ext in _VIDEO_MIMES:
        return _VIDEO_MIMES[ext], "video"
    if ext in ("md", "markdown"):
        return "text/markdown; charset=utf-8", "markdown"
    if ext == "csv":
        return "text/csv; charset=utf-8", "table"
    if ext == "tsv":
        return "text/tab-separated-values; charset=utf-8", "table"
    if ext in ("json", "jsonl", "geojson"):
        return "application/json; charset=utf-8", "json"
    if ext in _TEXT_EXTS or path.name.lower() in ("dockerfile", "makefile", "readme", "license"):
        return "text/plain; charset=utf-8", "text"
    guessed = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if guessed.startswith("text/"):
        return f"{guessed}; charset=utf-8", "text"
    return guessed, "file"


def extract_workspace_paths(text: str, limit: int = MAX_PATHS_PER_RESOLVE) -> list[str]:
    """Extract candidate sandbox workspace paths mentioned in prose or logs.

    URL spans are blanked first (same length, so offsets keep their order): a
    path inside an http(s) URL, bare or as a Markdown link destination, is
    part of that link and is never returned.
    """
    s = _mask_url_spans(str(text or ""))
    if not s.strip():
        return []
    hits: list[tuple[int, str]] = []
    for match in _ABS_PATH_RE.finditer(s):
        p = match.group(0).strip().rstrip(_TRAIL_PUNCT)
        if p and not p.endswith("/") and ".." not in p:
            hits.append((match.start(), p))
    for match in _REL_PATH_RE.finditer(s):
        p = match.group(1).strip().rstrip(_TRAIL_PUNCT)
        if p and not p.endswith("/") and ".." not in p:
            hits.append((match.start(), p))
    hits.sort(key=lambda pair: pair[0])
    out: list[str] = []
    seen: set[str] = set()
    for _, p in hits:
        if p not in seen:
            seen.add(p)
            out.append(p)
            if len(out) >= limit:
                break
    return out


def describe_user_file(user_id: int, raw_path: str) -> dict | None:
    """Resolve ``raw_path`` inside the user's workspace and return preview metadata."""
    found = resolve_user_file(user_id, raw_path)
    if not found:
        return None
    resolved, canonical = found
    try:
        st = resolved.stat()
    except OSError:
        return None
    mime, kind = classify_file(resolved)
    q = quote(canonical, safe="/")
    return {
        "raw_path": raw_path,
        "rel_path": canonical,
        "name": resolved.name,
        "ext": resolved.suffix.lstrip(".").lower(),
        "size": int(st.st_size),
        "mtime": int(st.st_mtime),
        "mime": mime,
        "kind": kind,
        "preview_url": f"/api/files/raw?path={q}&inline=1",
        "download_url": f"/api/files/raw?path={q}",
    }


def describe_artifact_row(user_id: int, art: dict) -> dict | None:
    """Return preview metadata for a saved Library artifact row, if it exists."""
    raw_path = str(art.get("path") or "").strip()
    if raw_path:
        ws = describe_user_file(user_id, raw_path)
        if ws is not None:
            if art.get("title"):
                ws["title"] = str(art["title"])
            return ws
    base = (Path(config.SANDBOX_ROOT) / str(user_id) / "config").resolve()
    if not raw_path or not base.is_dir():
        return None
    try:
        resolved = (base / raw_path).resolve(strict=True)
        if not resolved.is_relative_to(base) or not resolved.is_file():
            return None
        st = resolved.stat()
    except (OSError, RuntimeError):
        return None
    if st.st_size > MAX_SERVE_BYTES:
        return None
    mime, kind = classify_file(resolved)
    aid = art.get("id")
    return {
        "raw_path": raw_path,
        "rel_path": resolved.relative_to(base).as_posix(),
        "name": str(art.get("title") or resolved.name),
        "ext": resolved.suffix.lstrip(".").lower(),
        "size": int(st.st_size),
        "mtime": int(st.st_mtime),
        "mime": mime,
        "kind": kind,
        "preview_url": f"/api/artifacts/{aid}/raw?inline=1",
        "download_url": f"/api/artifacts/{aid}/raw",
    }


@router.post("/resolve")
def files_resolve(body: dict, request: Request):
    """Batch-check candidate workspace paths for existence and preview metadata."""
    user = user_from_request(request)
    raw_paths = (body or {}).get("paths")
    if not isinstance(raw_paths, list):
        return JSONResponse({"detail": "paths must be a list"}, status_code=400)
    seen_canonical: set[str] = set()
    items: list[dict] = []
    for raw in raw_paths[:MAX_PATHS_PER_RESOLVE]:
        if not isinstance(raw, str):
            continue
        item = describe_user_file(user["id"], raw)
        if not item:
            continue
        canonical = item["rel_path"]
        if canonical in seen_canonical:
            continue
        seen_canonical.add(canonical)
        items.append(item)
    return {"items": items}


@router.get("/raw")
def files_raw(request: Request, path: str = "", inline: int = 0):
    """Serve one jailed workspace file for download or sandboxed inline preview."""
    user = user_from_request(request)
    found = resolve_user_file(user["id"], path)
    if not found:
        return JSONResponse({"detail": "file not found"}, status_code=404)
    resolved, _canonical = found
    mime, kind = classify_file(resolved)
    allow_inline = bool(inline) and kind != "file"
    if allow_inline and kind in ("html", "svg"):
        csp = HTML_PREVIEW_CSP
    elif allow_inline and kind == "pdf":
        csp = PDF_PREVIEW_CSP
    else:
        csp = security.RAW_CSP
    return FileResponse(
        resolved,
        media_type=mime,
        filename=resolved.name,
        content_disposition_type="inline" if allow_inline else "attachment",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": csp,
            "Cache-Control": "private, no-cache",
        },
    )
