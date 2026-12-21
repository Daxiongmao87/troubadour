"""gh #68 regression: persona files the user can actually own.

The agent's self-model is three files (MEMORY/SOUL/IDENTITY) read at
prompt build; everything else - tool quirks, working rules, facts
about the person - gets squeezed into a flat MEMORY list, nothing
tells the model when the files were read, and the API gives the UI no
edit stamp. This slice pins the server half the issue prescribes:

1. The persona set grows to six: AGENTS.md (how work gets done here),
   TOOLS.md (what is unique to this machine), USER.md (who the user
   is). Unknown names stay refused - the closed set is the control.
2. The system prompt re-reads them and says when they were read: the
   prompt carries a line saying the files are read at the start of
   every conversation, and USER.md carries the anti-dossier guard -
   don't assume what the user hasn't told you - even while USER.md is
   still the bare template.
3. memory.write gets a destination: a ``file`` parameter (optional,
   default MEMORY) so a tool quirk lands in TOOLS.md instead of the
   flat list. An unknown file answers as a tool error, never a crash.
4. GET /api/memory/{name} answers with the file's edit stamp
   (``mtime``, epoch seconds) so the UI can show "edited 3 days ago";
   PUT then GET round-trips text and the stamp moves.

Expected values above were written before implementing anything.
Parts A-B are GPU-free (temp store, no endpoint). Part C boots the
real server on TB_PORT (default 9661) - no LLM turn is driven.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "9661")
BASE = f"http://127.0.0.1:{PORT}"
TS = int(time.time())
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:140]}]" if detail else ""))


class Stub:
    pass


def part_ab(tmp: Path) -> None:
    """Store, prompt, and tool contract - in process, no endpoint."""
    from server import config
    from server.db import MEMORY_NAMES, Store
    from agentcore import prompts, tools

    config.SANDBOX_ROOT = str(tmp / "sand")
    config.UPLOAD_ROOT = str(tmp / "up")
    store = Store(str(tmp / "a.db"))
    uid = store.create_user(f"pf-a{TS}@x.io", "pass-123")
    uid2 = store.create_user(f"pf-b{TS}@x.io", "pass-123")
    chat = store.chat_create(uid, "Main")["id"]

    def ex(name, args, user_id=uid):
        return tools.execute(user_id, name, args, store, Stub(),
                             {"sandbox_root": str(tmp / "sand")}, chat)

    check("A1 memory set grows to six names",
          {"AGENTS", "TOOLS", "USER"} <= set(MEMORY_NAMES),
          str(MEMORY_NAMES))
    try:
        seeded = (store.memory_read(uid, "AGENTS"),
                  store.memory_read(uid, "TOOLS"),
                  store.memory_read(uid, "USER"))
        check("A2 new files seed their own template",
              seeded == ("# AGENTS\n", "# TOOLS\n", "# USER\n"),
              repr(seeded))
        store.memory_write(uid, "TOOLS", "quirk-marker-toolv1")
        check("A3 store writes the new files",
              "quirk-marker-toolv1" in store.memory_read(uid, "TOOLS"),
              "")
    except Exception as exc:  # noqa: BLE001 - red before the set grows
        check("A2 new files seed their own template", False, repr(exc))
        check("A3 store writes the new files", False, "unreachable")

    try:
        store.memory_write(uid, "AGENTS", "agents-marker-a7")
        store.memory_write(uid, "USER", "user-marker-u9")
        sys_p = prompts.system(uid, store)
        missing = [m for m in ("quirk-marker-toolv1", "agents-marker-a7",
                               "user-marker-u9") if m not in sys_p]
        check("A4 prompt carries AGENTS, TOOLS and USER content",
              not missing, f"missing={missing}")
        check("A5 prompt says the files are read at conversation start",
              "start of every conversation" in sys_p,
              sys_p[:120])
        check("A6 USER guard: never assume what they haven't told you",
              "haven't told you" in sys_p, "")
        sys2 = prompts.system(uid2, store)
        check("A6b guard holds on a fresh user with template files",
              "haven't told you" in sys2, "")
        check("A7 files are per-user: peer prompt carries no markers",
              "quirk-marker-toolv1" not in sys2
              and "agents-marker-a7" not in sys2, "")
    except Exception as exc:  # noqa: BLE001
        for n in ("A4 prompt carries AGENTS, TOOLS and USER content",
                  "A5 prompt says the files are read at conversation "
                  "start",
                  "A6 USER guard: never assume what they haven't told you",
                  "A6b guard holds on a fresh user with template files",
                  "A7 files are per-user: peer prompt carries no markers"):
            check(n, False, repr(exc))

    sch = {s["function"]["name"]: s for s in tools.schemas_for({})}
    mp = sch.get("memory.write", {}).get("function", {}) \
        .get("parameters", {})
    check("B1 memory.write schema gains a file destination",
          "file" in mp.get("properties", {}), str(sorted(
              mp.get("properties", {}))))
    check("B2 file is optional: default stays MEMORY",
          mp.get("required") == ["text"], str(mp.get("required")))

    try:
        ok, out = ex("memory.write", {"text": "audio needs pactl",
                                      "file": "TOOLS"})
        check("B3 quirk notes land in TOOLS.md",
              ok and "audio needs pactl"
              in store.memory_read(uid, "TOOLS"), out[:120])
        check("B3b the quirk did not leak into MEMORY.md",
              "audio needs pactl" not in store.memory_read(uid, "MEMORY"),
              "")
        ok, _ = ex("memory.write",
                   {"text": "user likes terse answers"})
        check("B4 no file parameter still writes MEMORY.md",
              ok and "user likes terse answers"
              in store.memory_read(uid, "MEMORY"), "")
        ok, out = ex("memory.write", {"text": "nope", "file": "NOPE"})
        check("B5 unknown file answers as a tool error, not a crash",
              (not ok) and "unknown memory file" in out, out[:120])
    except Exception as exc:  # noqa: BLE001 - red before the fix
        for n in ("B3 quirk notes land in TOOLS.md",
                  "B3b the quirk did not leak into MEMORY.md",
                  "B4 no file parameter still writes MEMORY.md",
                  "B5 unknown file answers as a tool error, not a crash"):
            check(n, False, repr(exc))


def part_c(tmp: Path) -> None:
    """The HTTP half: edit stamp, round-trip, closed-set refusal."""
    env = dict(os.environ,
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "e.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand-http"),
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1",
               TROUBADOUR_NIGHTLY_ENABLED="false")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        from scripts.release_smoke import STARTUP_POLL_S, STARTUP_WINDOW_S
        started = time.monotonic()
        while srv.poll() is None and time.monotonic() - started < STARTUP_WINDOW_S:
            try:
                if requests.get(f"{BASE}/", timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(STARTUP_POLL_S)
        else:
            check("C0 server booted", False,
                  f"elapsed={time.monotonic() - started:.2f}s rc={srv.poll()}")
            return
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": f"pf-c{TS}@x.io",
                         "password": "persona-pass-1"}, timeout=10)
        check("C0 register", r.status_code == 201,
              f"{r.status_code} {r.text[:90]}")
        if r.status_code != 201:
            return

        r = s.get(f"{BASE}/api/memory/AGENTS", timeout=10)
        j = r.json() if r.status_code == 200 else {}
        check("C1 GET AGENTS seeds its template",
              r.status_code == 200
              and str(j.get("text", "")).startswith("# AGENTS"),
              f"{r.status_code} {r.text[:90]}")
        check("C2 GET carries the edit stamp mtime",
              isinstance(j.get("mtime"), (int, float))
              and abs(time.time() - float(j.get("mtime") or 0)) < 300,
              str(j.get("mtime")))
        r = s.get(f"{BASE}/api/memory/tools", timeout=10)
        check("C3 lowercase name normalizes (closed set, case-insensitive)",
              r.status_code == 200, f"{r.status_code} {r.text[:90]}")

        first = s.get(f"{BASE}/api/memory/TOOLS", timeout=10).json()
        r = s.put(f"{BASE}/api/memory/TOOLS",
                  json={"text": "audio needs pactl sink 1\n"}, timeout=10)
        time.sleep(1.05)
        got = s.get(f"{BASE}/api/memory/TOOLS", timeout=10)
        gj = got.json() if got.status_code == 200 else {}
        check("C4 PUT then GET round-trips the file",
              r.status_code == 200
              and gj.get("text") == "audio needs pactl sink 1\n",
              f"{r.status_code} {got.text[:90]}")
        check("C5 the edit stamp moves after an edit",
              float(gj.get("mtime") or 0) > float(first.get("mtime") or 0),
              f"{first.get('mtime')} -> {gj.get('mtime')}")

        r = s.get(f"{BASE}/api/memory/NOPE", timeout=10)
        check("C6 control: unknown names stay refused (GET)",
              r.status_code == 400
              and "unknown memory file" in r.text.lower(),
              f"{r.status_code} {r.text[:90]}")
        r = s.put(f"{BASE}/api/memory/NOPE", json={"text": "x"},
                  timeout=10)
        check("C7 control: unknown names stay refused (PUT)",
              r.status_code == 400, f"{r.status_code} {r.text[:90]}")
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
            srv.wait()


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="pf68"))
    try:
        part_ab(tmp)
        part_c(tmp)
    finally:
        pass
    total = len(RESULTS)
    bad = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {total} FAIL {len(bad)}")
    for n in bad:
        print(f"  FAIL {n}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
