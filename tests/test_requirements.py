"""requirements.txt is enough to start the server.

A fresh ``pip install -r requirements.txt`` in a clean virtualenv used to
produce a server that refused to boot: the upload route takes ``Form`` and
``UploadFile`` fields, which FastAPI parses with ``python-multipart``, and that
package was never listed (the development machine happened to have it). Every
suite ran on that machine, so none of them could notice.

Expected values, written before measuring anything:

1. every third-party module imported by the runtime packages (server/,
   agentcore/, sandboxctl/) is provided by a pinned requirement;
2. FastAPI features that need an extra package list it: ``Form``/``File``/
   ``UploadFile`` need ``python-multipart``;
3. every requirement is pinned to an exact version (``==``), so an install
   today is the install that was tested.

Static and instant: reads the source and the manifest, installs nothing.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS: list[tuple[str, bool]] = []

#: import name -> the requirement that provides it
PROVIDES = {"fastapi": "fastapi", "starlette": "starlette", "uvicorn": "uvicorn",
            "websockets": "websockets", "requests": "requests", "PIL": "pillow",
            "multipart": "python-multipart", "ddgs": "ddgs"}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:170]}")


pins = {}
for line in (ROOT / "requirements.txt").read_text().splitlines():
    line = line.split("#")[0].strip()
    if line:
        pins[re.split(r"[=<>~!]", line)[0].strip().lower()] = line

local = {p.name for p in ROOT.iterdir() if p.is_dir()}
used: dict[str, str] = {}
uses_form = False
for pkg in ("server", "agentcore", "sandboxctl"):
    for path in (ROOT / pkg).rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mods = [node.module.split(".")[0]]
            for m in mods:
                if m not in sys.stdlib_module_names and m not in local:
                    used.setdefault(m, str(path.relative_to(ROOT)))
            if isinstance(node, ast.ImportFrom) and node.module == "fastapi":
                uses_form |= any(a.name in ("Form", "File", "UploadFile") for a in node.names)

unknown = sorted(m for m in used if m not in PROVIDES)
check("every third-party import is a known requirement", not unknown,
      f"unmapped imports: {[(m, used[m]) for m in unknown]}")
missing = sorted(PROVIDES[m] for m in used if m in PROVIDES and PROVIDES[m] not in pins)
check("...and each is pinned in requirements.txt", not missing, f"missing: {missing}")
check("form/upload fields come with python-multipart pinned",
      not uses_form or "python-multipart" in pins, f"uses_form={uses_form}")
loose = sorted(p for p, line in pins.items() if "==" not in line)
check("every requirement is pinned with ==", not loose, f"loose: {loose}")

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
