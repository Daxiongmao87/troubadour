#!/usr/bin/env python3
"""Probe-based check of the compaction summary on a real conversation.

    python3 scripts/eval_compaction.py DB USER_ID CHAT_ID FROM_SEQ TO_SEQ PROBES.json

Summarises the events FROM_SEQ..TO_SEQ of one chat exactly as the fold would (fresh
prompt, the account's configured endpoint, the window's summary cap), then asks the
model each probe question with ONLY that summary as its memory and scores the answers
by keyword. PROBES.json is a list of ``[question, keyword, keyword, ...]``.

Why this and not "does it read well": a summary is good when an assistant that has
lost the transcript can still answer what the transcript decided (the probe method of
Factory's compression evaluation). Run it on a COPY of the database: it reads only.
It calls the account's model, so it costs one long request and a few short ones.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("TROUBADOUR_ENV_FILE", "")
os.environ["TROUBADOUR_DB_PATH"] = sys.argv[1]

from agentcore import client, fold, summary  # noqa: E402
from server.db import Store  # noqa: E402


def main() -> int:
    db, uid, chat, lo, hi, probes_path = sys.argv[1:7]
    store = Store(db)
    cfg = dict(store.settings_get(int(uid)))
    cfg["timeout"] = 900
    cfg["context_window"] = int(cfg.get("context_window") or cfg.get("context_window_detected") or 0)
    span = [e for e in store.events_after(int(chat), 0) if int(lo) < e["seq"] <= int(hi)]
    covered, _ = fold._project(iter(span))
    ask, dropped = fold._fit_ask(
        [{"role": "system", "content": summary.SUMMARIZE_SYS_FRESH}],
        [{"role": "user", "content": summary.SUMMARIZE_ASK_FRESH}], covered, 150000)
    cap = summary._summary_tokens(cfg)
    t0 = time.time()
    reply = client.chat(cfg, ask, None, max_tokens=cap + summary._SUMMARY_HEADROOM_TOKENS)
    text, complete = summary.extract_summary(reply.get("content"), reply.get("finish_reason"))
    print(f"{len(span)} events -> summary of {len(text)} chars in {time.time() - t0:.0f}s, "
          f"complete={complete}, input dropped={dropped}")
    passed = 0
    probes = json.loads(Path(probes_path).read_text())
    for question, *need in probes:
        a = client.chat(dict(cfg, timeout=300), [
            {"role": "system", "content": "This is your memory of an earlier conversation:\n\n" + text},
            {"role": "user", "content": question + " Answer briefly from memory only; say 'not in memory' if absent."}],
            None, max_tokens=1500)
        ans = a.get("content") or ""
        ok = all(n.lower() in ans.lower() for n in need)
        passed += ok
        print(f"{'PASS' if ok else 'MISS'} {question}\n     {ans[:200]!r}")
    print(f"probes passed: {passed}/{len(probes)}")
    return 0 if complete and passed == len(probes) else 1


if __name__ == "__main__":
    sys.exit(main())
