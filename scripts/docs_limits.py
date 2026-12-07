"""The limit ledger check for scripts/check_docs.py (CONTRIBUTING.md, "A limit
needs evidence").

A setting that reads as a limit needs a row in the limit ledger, which is where
it states its kind and the evidence that requires it, so a new cap cannot arrive
without being written down and reviewed.
"""
from __future__ import annotations

import re
from pathlib import Path

LIMIT_LEDGER = "docs/generation-caps.md"
LIMIT_NAME_RE = re.compile(
    r"MAX|LIMIT|CAP|TIMEOUT|FLOOR|RESERVE|TTL|RETRIES|BACKOFF|COOLDOWN|IDLE|TURNS|DAYS"
    r"|SHARES|PIDS|MEMORY|CPUS|WINDOW|_S$|_MB$|_KB$|BYTES|CHARS|TOKENS")


def check(root: Path, settings: set[str]) -> list[str]:
    limits = sorted(n for n in settings if LIMIT_NAME_RE.search(n))
    if not limits:
        return []
    ledger = root / LIMIT_LEDGER
    if not ledger.is_file():
        return [f"{LIMIT_LEDGER} is missing; it must list {limits[0]}"]
    text = ledger.read_text(encoding="utf-8")
    return [f"{LIMIT_LEDGER}: {name} reads as a limit but has no row in the limit "
            f"ledger (give its kind and the evidence that requires it)"
            for name in limits if name not in text]
