"""Every PNG image fixture under troubadour/tests is a well-formed PNG.

#46: a hand-written 1x1 fixture carried a bad IDAT CRC and desynchronised
chunk framing, so Chromium reported naturalWidth 0 while byte-level
upload checks passed. This pins the fixture class: every constant that
claims to be a PNG image (signature plus more than a tiny stub) must have
valid chunk framing, CRCs, an inflating IDAT and no trailing bytes, and
no two test files may carry their own copy of the same fixture bytes.

Run standalone: python3 tests/test_png_fixtures.py
"""
from __future__ import annotations

import ast
import base64
import hashlib
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SIGNATURE = b"\x89PNG\r\n\x1a\n"
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f" [{detail}]" if detail and not ok else ""))
    if not ok:
        FAILED.append(name)


def walk(png: bytes) -> str:
    """Return '' for a clean PNG, or a description of the first defect."""
    if not png.startswith(SIGNATURE):
        return "no PNG signature"
    i = 8
    chunks = []
    idat = bytearray()
    while i < len(png):
        if i + 8 > len(png):
            return "truncated chunk header"
        length = struct.unpack(">I", png[i:i + 4])[0]
        kind = png[i + 4:i + 8]
        if i + 12 + length > len(png):
            return f"{kind!r} length {length} exceeds file"
        data = png[i + 8:i + 8 + length]
        crc = struct.unpack(">I", png[i + 8 + length:i + 12 + length])[0]
        if crc != (zlib.crc32(kind + data) & 0xFFFFFFFF):
            return f"{kind!r} CRC mismatch"
        chunks.append(kind)
        if kind == b"IDAT":
            idat += data
        i += 12 + length
        if kind == b"IEND":
            break
    if not chunks or chunks[0] != b"IHDR":
        return "IHDR is not the first chunk"
    if not chunks or chunks[-1] != b"IEND":
        return "no IEND"
    if i != len(png):
        return f"{len(png) - i} trailing bytes"
    try:
        d = zlib.decompressobj()
        d.decompress(bytes(idat))
        if not d.eof or d.unused_data:
            return "IDAT does not inflate cleanly"
    except zlib.error as exc:
        return f"IDAT inflate failed: {exc}"
    return ""


def candidates(src: str):
    """Yield (line, bytes) for constants that claim to be a PNG image."""
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant):
            continue
        value = node.value
        if isinstance(value, str):
            text = "".join(value.split())
            if text.startswith("iVBOR"):
                try:
                    value = base64.b64decode(text, validate=True)
                except Exception:
                    continue
            elif text.lower().startswith("89504e47"):
                try:
                    value = bytes.fromhex(text)
                except ValueError:
                    continue
            else:
                continue
        if not isinstance(value, bytes) or not value.startswith(SIGNATURE):
            continue
        if len(value) <= 32:      # intentional tiny stubs, not image fixtures
            continue
        yield node.lineno, value


def main() -> int:
    seen: dict[str, list[str]] = {}
    total = 0
    for path in sorted(ROOT.rglob("*.py")):
        if path.name == Path(__file__).name:
            continue
        src = path.read_text(errors="replace")
        for line, png in candidates(src):
            total += 1
            rel = str(path.relative_to(ROOT))
            sha = hashlib.sha256(png).hexdigest()
            seen.setdefault(sha, []).append(f"{rel}:{line}")
            why = walk(png)
            check(f"{rel}:{line} is a well-formed PNG", not why, why)
    for sha, places in sorted(seen.items()):
        files = {p.split(":")[0] for p in places}
        check(f"fixture {sha[:12]} has one home", len(files) <= 1,
              "copies in " + ", ".join(sorted(places)))
    print(f"checked {total} PNG fixture constants, {len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
