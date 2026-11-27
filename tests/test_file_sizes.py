"""No tracked source or document file is over 1000 lines (CONTRIBUTING.md).

A long file is a file that has stopped having one job: server/db.py reached
2,400 lines before it was split into server/storage/. This keeps the rule a
check instead of a habit. Expected value, written first: every tracked file with
a code or text extension has at most ``LIMIT`` lines.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIMIT = 1000
EXTS = {".py", ".js", ".css", ".html", ".sh", ".md", ".json", ".toml", ".yml", ".yaml"}

tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True)
if tracked.returncode != 0:
    print("SKIP file sizes [not a git checkout]")
    print("TOTAL 0 FAIL 0")
    sys.exit(0)

over = []
count = 0
for rel in tracked.stdout.split():
    path = ROOT / rel
    if path.suffix in EXTS and path.is_file():
        count += 1
        lines = path.read_text(errors="replace").count("\n") + 1
        if lines > LIMIT:
            over.append((rel, lines))
print(f"{'PASS' if not over else 'FAIL'} no tracked file exceeds {LIMIT} lines "
      f"[{count} checked; over: {over}]")
print(f"TOTAL 1 FAIL {1 if over else 0}")
sys.exit(1 if over else 0)
