"""``.env`` is read, but the environment wins and only TROUBADOUR_* is trusted.

The README and .env.example say "copy to .env and edit"; the server used to
read the process environment only, so that did nothing. Expected values,
written before measuring anything (each probe is a fresh interpreter, because
the config is read once at import):

1. a ``TROUBADOUR_PORT=9191`` line in ./.env sets config.PORT;
2. the same variable in the real environment beats the file (PORT 7000);
3. ``export`` prefixes, quotes, comments and blank lines parse
   (``export TROUBADOUR_BIND="127.0.0.1"``);
4. a name outside TROUBADOUR_* (``PATH=/nowhere``) is ignored;
5. ``TROUBADOUR_ENV_FILE=`` (empty) skips the file, and a path in it loads
   that file instead of ./.env.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:150]}")


def probe(cwd: str, extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("TROUBADOUR_")}
    env["PYTHONPATH"] = ROOT
    env.update(extra or {})
    out = subprocess.run(
        [sys.executable, "-c",
         "import os; from server import config; "
         "print(config.PORT, config.BIND, os.environ.get('PATH', '')[:8])"],
        cwd=cwd, env=env, capture_output=True, text=True)
    port, bind, path = (out.stdout.split() + ["", "", ""])[:3]
    return {"port": port, "bind": bind, "path": path, "err": out.stderr[-200:]}


with tempfile.TemporaryDirectory() as tmp:
    with open(os.path.join(tmp, ".env"), "w") as fh:
        fh.write('# comment\n\nTROUBADOUR_PORT=9191\nexport TROUBADOUR_BIND="127.0.0.1"\n'
                 "PATH=/nowhere\n")
    got = probe(tmp)
    check("./.env sets a value", got["port"] == "9191", str(got))
    check("export prefix and quotes parse", got["bind"] == "127.0.0.1", str(got))
    check("a name outside TROUBADOUR_* is ignored", got["path"] != "/nowhere", str(got))
    check("the real environment wins",
          probe(tmp, {"TROUBADOUR_PORT": "7000"})["port"] == "7000")
    check("an empty TROUBADOUR_ENV_FILE skips the file",
          probe(tmp, {"TROUBADOUR_ENV_FILE": ""})["port"] == "8123")
    other = os.path.join(tmp, "other.env")
    with open(other, "w") as fh:
        fh.write("TROUBADOUR_PORT=9292\n")
    check("TROUBADOUR_ENV_FILE names another file",
          probe(tmp, {"TROUBADOUR_ENV_FILE": other})["port"] == "9292")
with tempfile.TemporaryDirectory() as empty:
    check("no .env at all is fine", probe(empty)["port"] == "8123")

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
