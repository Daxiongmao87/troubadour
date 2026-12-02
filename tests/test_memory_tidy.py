"""gh #68 scope 3: the nightly tidy pass and the forget path.

`memory.write` reads then appends, so MEMORY.md only ever grows - the
issue's own author is the counterexample: 19KB of flat prose mixing
four categories with inline corrections, until stale lines became
false claims the agent trusted. Two mechanisms pin the failure:

1. A nightly curation pass (`server/tidy.py`, wired into the nightly
   job list). The file is load-bearing, so the pass may only shrink
   it inside a safe band: a file under MEMORY_TIDY_FLOOR chars is
   left alone and no LLM is called; an empty reply, a reply that
   grew the file past MEMORY_TIDY_MAX_RATIO, or one that gutted it
   below MEMORY_TIDY_MIN_RATIO is discarded; any error leaves the
   file exactly as it was.
2. `memory.forget` - the agent-side "forget X": deletes every line
   mentioning a phrase from a memory file (default MEMORY), answers
   how many lines went, and never crashes on a bad name or no match.

Expected values written before implementing anything. GPU-free:
temp store, scripted ask, no server and no endpoint.
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:140]}]" if detail else ""))


class Stub:
    pass


BIG = "# MEMORY\n" + "- likes coffee a lot\n" * 4   # 97 chars


def part_a(tmp: Path, store, uid) -> None:
    from server import config
    config.MEMORY_TIDY_FLOOR = 50
    try:
        from server import tidy
        store.memory_write(uid, "MEMORY", "# MEMORY\n")
        calls: list = []
        wrote = tidy.tidy(store, uid, {}, 0,
                          ask=lambda s, p: calls.append(1) or "x")
        check("A1 small file is left alone, LLM untouched",
              not wrote and not calls
              and store.memory_read(uid, "MEMORY") == "# MEMORY\n",
              f"wrote={wrote} calls={calls}")

        store.memory_write(uid, "MEMORY", BIG)
        cap: dict = {}

        def good(s, p):
            cap["p"] = p
            return "## Facts\n- likes coffee a lot"

        wrote = tidy.tidy(store, uid, {}, 0, ask=good)
        check("A2 good reply rewrites the file, one call",
              wrote and cap["p"] == BIG
              and store.memory_read(uid, "MEMORY")
              == "## Facts\n- likes coffee a lot\n",
              repr(store.memory_read(uid, "MEMORY"))[:120])
        check("A3 the file itself is the prompt payload",
              BIG in cap.get("p", ""), "")

        for label, reply in (("empty", ""),
                             ("grown", BIG * 2),
                             ("gutted", "## Facts")):
            store.memory_write(uid, "MEMORY", BIG)
            wrote = tidy.tidy(store, uid, {}, 0,
                              ask=lambda s, p, r=reply: r)
            check(f"A4 {label} reply discarded, file kept",
                  not wrote and store.memory_read(uid, "MEMORY") == BIG,
                  f"wrote={wrote}")

        def boom(s, p):
            raise RuntimeError("endpoint down")
        store.memory_write(uid, "MEMORY", BIG)
        wrote = tidy.tidy(store, uid, {}, 0, ask=boom)
        check("A5 LLM error keeps the file, raises nothing",
              not wrote and store.memory_read(uid, "MEMORY") == BIG,
              f"wrote={wrote}")

        store.memory_write(uid, "MEMORY", BIG)
        wrote = tidy.tidy(store, uid, {}, 0,
                          ask=lambda s, p: BIG.strip())
        check("A6 identical reply is a no-op",
              not wrote and store.memory_read(uid, "MEMORY") == BIG,
              f"wrote={wrote}")
        check("A7 curation sections and no-fabrication are the contract",
              "Commitments" in tidy.SYSTEM
              and "never add facts" in tidy.SYSTEM, tidy.SYSTEM[:120])
    except (ImportError, AttributeError) as exc:  # red pre-tidy.py
        for n in ("A1 small file is left alone, LLM untouched",
                  "A2 good reply rewrites the file, one call",
                  "A3 the file itself is the prompt payload",
                  "A4 empty reply discarded, file kept",
                  "A4 grown reply discarded, file kept",
                  "A4 gutted reply discarded, file kept",
                  "A5 LLM error keeps the file, raises nothing",
                  "A6 identical reply is a no-op",
                  "A7 curation sections and no-fabrication are the "
                  "contract"):
            check(n, False, repr(exc))


def part_b(tmp: Path, store, uid, chat) -> None:
    from agentcore import prompts, tools
    try:
        tools.TOOL_CLASS["memory.forget"]
    except KeyError:
        pass  # red lands via B6; keep the rest reportable

    def ex(args):
        return tools.execute(uid, "memory.forget", args, store, Stub(),
                             {"sandbox_root": str(tmp / "sand")}, chat)

    try:
        store.memory_write(uid, "MEMORY",
                           "# MEMORY\n- headless port 9333\n"
                           "- likes coffee\n- Headless port is 9333\n")
        ok, out = ex({"text": "headless"})
        mem = store.memory_read(uid, "MEMORY")
        check("B1 forget deletes every mentioning line, keeps the rest",
              ok and "headless" not in mem.lower()
              and "likes coffee" in mem and "2" in out, out[:120])
        check("B2 control: the untouched line is byte-kept",
              "- likes coffee\n" in mem, repr(mem)[:120])

        store.memory_write(uid, "TOOLS", "# TOOLS\n- audio sink 1\n")
        store.memory_write(uid, "MEMORY", "# MEMORY\n- audio is fine\n")
        ok, _ = ex({"text": "sink", "file": "TOOLS"})
        check("B3 file parameter targets the chosen file",
              ok and "sink" not in store.memory_read(uid, "TOOLS")
              and "audio is fine" in store.memory_read(uid, "MEMORY"),
              "")

        before = store.memory_read(uid, "MEMORY")
        ok, out = ex({"text": "zebra"})
        check("B4 no match answers ok and changes nothing",
              ok and store.memory_read(uid, "MEMORY") == before
              and "0" in out, out[:120])

        ok, out = ex({"text": "x", "file": "NOPE"})
        check("B5 unknown file is a tool error, not a crash",
              not ok and "unknown memory file" in out, out[:120])
        ok, out = ex({"text": "   "})
        check("B6 blank phrase refused", not ok, out[:120])

        sch = {s["function"]["name"]: s
               for s in tools.schemas_for({})}
        props = (sch.get("memory.forget", {}).get("function", {})
                 .get("parameters", {}))
        check("B7 memory.forget rides the schemas and is class write",
              "text" in props.get("properties", {})
              and "file" in props.get("properties", {})
              and props.get("required") == ["text"]
              and tools.TOOL_CLASS.get("memory.forget") == "write",
              f"{sorted(props.get('properties', {}))} "
              f"{tools.TOOL_CLASS.get('memory.forget')!r}")
        check("B8 the system prompt teaches the forget path",
              "memory.forget" in prompts.system(uid, store), "")
    except Exception as exc:  # noqa: BLE001 - red before the tool lands
        for n in ("B1 forget deletes every mentioning line, keeps the rest",
                  "B2 control: the untouched line is byte-kept",
                  "B3 file parameter targets the chosen file",
                  "B4 no match answers ok and changes nothing",
                  "B5 unknown file is a tool error, not a crash",
                  "B6 blank phrase refused",
                  "B7 memory.forget rides the schemas and is class write",
                  "B8 the system prompt teaches the forget path"):
            check(n, False, repr(exc))


def part_c() -> None:
    try:
        from server import nightly
        labels = [label for label, _, _ in
                  nightly._jobs(None, None, 1, {}, 0)]
        # the Feed has its own pass (nightly.feed_refresh), not a nightly job
        check("C1 nightly job list carries the memory tidy",
              labels == ["Interest distillation", "Public watch checks",
                         "Browser watch checks", "Open thread checks",
                         "Memory tidy"], str(labels))
    except Exception as exc:  # noqa: BLE001 - red before the refactor
        check("C1 nightly job list carries the memory tidy", False,
              repr(exc))


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tidy68"))
    from server import config
    config.SANDBOX_ROOT = str(tmp / "sand")
    config.UPLOAD_ROOT = str(tmp / "up")
    from server.db import Store
    store = Store(str(tmp / "t.db"))
    uid = store.create_user(f"tidy68{int(time.time())}@x.io", "pass-123")
    chat = store.chat_create(uid, "Main")["id"]
    part_a(tmp, store, uid)
    part_b(tmp, store, uid, chat)
    part_c()
    bad = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(bad)}")
    for n in bad:
        print(f"  FAIL {n}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
