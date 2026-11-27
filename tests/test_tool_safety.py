"""shell.readonly cannot be talked into writing, and dotfile paths survive
(reliability audit S-2, T-1).

Mechanism pinned in agentcore/tools.py:

  * ``shell.readonly`` is class ``read`` -- it runs with NO approval
    card, because it promises not to change anything. Its guard only
    looked at the first word and at ``; | & ` $ (``. A newline, a
    redirect, ``find -delete/-exec`` and ``git`` write subcommands all
    walked past it, so a "read" tool could write. The guard now rejects
    line breaks, redirects, find's mutating primaries, git options
    before the subcommand and any git subcommand outside a read-only
    list, and ``file -C`` (compiles a magic file to disk).
  * ``_path`` turned a relative ``.gitignore`` into ``gitignore``
    (``lstrip('./')`` strips every leading dot): the agent wrote the
    wrong file and never knew. Only a leading ``./`` is dropped now.

Every refused command must never reach ``sandbox.run``: the stub counts
calls, so a refusal that still ran would show as a call.

Script-style like the other tests/: PASS/FAIL per check, non-zero exit
on any FAIL. In-process, no sandbox, no server.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agentcore import tools  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


class Box:
    """Sandbox stand-in that records every command it is asked to run."""

    def __init__(self) -> None:
        self.cmds: list[str] = []

    def run(self, uid, cmd, stdin=None, secrets=None):
        self.cmds.append(cmd)
        return {"rc": 0, "out": "ran", "err": ""}


def ro(cmd: str):
    box = Box()
    ok, out = tools.execute(1, "shell.readonly", {"cmd": cmd}, None, box,
                            {}, 1)
    return ok, out, box


REFUSE = [
    "ls\nrm -rf /home/guest/workspace",
    "ls\r\nid",
    "cat notes.txt > stolen.txt",
    "cat notes.txt >> stolen.txt",
    "ls < /etc/passwd",
    "ls; id",
    "ls | sh",
    "ls && id",
    "ls $(id)",
    "ls `id`",
    "find . -delete",
    "find . -name x -exec rm {} +",
    "find . -execdir rm {} +",
    "find . -fprint out.txt",
    "find . -fls out.txt",
    "git push origin main",
    "git commit -m x",
    "git checkout -- .",
    "git config user.name x",
    "git -c core.pager=sh log",
    "git --exec-path=/tmp log",
    "git log --output=out.txt",
    "file -C -m magic",
    "rm -rf /",
    "curl http://example.com",
]
for cmd in REFUSE:
    ok, out, box = ro(cmd)
    check(f"refused, never ran: {cmd!r}", (not ok) and not box.cmds,
          f"ok={ok} ran={box.cmds} out={out}")

ALLOW = [
    "ls -la /home/guest",
    "cat notes.txt",
    "grep -rn TODO .",
    "head -n 20 a.txt",
    "tail -n 5 a.txt",
    "wc -l a.txt",
    "find . -name '*.py'",
    "find . -type f -newer a.txt",
    "git status",
    "git log --oneline -5",
    "git diff HEAD~1",
    "git show HEAD",
    "df -h",
    "du -sh .",
    "pwd",
    "whoami",
]
for cmd in ALLOW:
    ok, out, box = ro(cmd)
    check(f"allowed and ran once: {cmd!r}", ok and box.cmds == [cmd],
          f"ok={ok} ran={box.cmds} out={out}")

# --- _path -------------------------------------------------------------------
WS = tools.WS
cases = {
    ".gitignore": f"{WS}/.gitignore",
    ".config/app/x.toml": f"{WS}/.config/app/x.toml",
    "./a/b.txt": f"{WS}/a/b.txt",
    "././a.txt": f"{WS}/a.txt",
    "a/b.txt": f"{WS}/a/b.txt",
    "": WS,
    ".": WS,
    None: WS,
    "/etc/hosts": "/etc/hosts",
}
for given, want in cases.items():
    got = tools._path(given)
    check(f"_path({given!r}) -> {want}", got == want, got)

box = Box()
ok, out = tools.execute(1, "fs.write", {"path": ".env", "content": "A=1"},
                        None, box, {}, 1)
check("fs.write of a dotfile targets the dotfile, not its stripped twin",
      ok and f"{WS}/.env" in box.cmds[0] and f"{WS}/env" not in box.cmds[0],
      box.cmds[0] if box.cmds else "no call")

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
