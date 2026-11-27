"""Run every suite in tests/ in isolation, in parallel, and summarise.

    python3 tests/run_all.py [--fast | --browser] [OUTDIR] [name-substring ...]

``--fast`` runs only the suites that need no browser (what a laptop without
Playwright can run, and CI's quick job); ``--browser`` only the ones that drive
Chromium. Neither flag: everything.

What it guarantees, because each of these once produced a "failure" that was
the harness and not the product:

* **A private base server.** Suites that drive a running server (the ones
  importing ``_tbbase``) get ``TB_BASE`` pointing at a throwaway server with
  its own DB, sandbox root and a docker stub that answers ``inspect`` and
  ``port``. They never see the live :8123 service. Suites that boot their own
  server (e2e among them) get no ``TB_BASE``.
* **A clean environment.** The base server's ``TROUBADOUR_*`` settings are not
  inherited (two processes sharing one SQLite file broke UNIQUE constraints).
* **Port blocks.** Each suite owns ten consecutive free ports (``TB_PORT`` is
  the first, ``TB_FAKE_PORT`` the sixth, ``TB_NOVNC_PORT`` the seventh); suites derive neighbours as +1/+2,
  and consecutive single ports collided.
* **Private state.** Unless a suite sets its own, its database, sandbox root and
  upload root are temp paths, so a suite can never touch ./data.
* **tmpfs temp data** (``/dev/shm`` when present): the slow disk stalls SQLite.

A suite prints ``PASS ...`` / ``FAIL ...`` / ``SKIP ... [reason]`` lines; a
SKIP is an environment gap said out loud (no real sandbox container, ...),
not a pass. Exit status is non-zero on any FAIL or non-zero suite exit.
Environment: ``J`` parallel jobs (default 6), ``SUITE_TIMEOUT`` seconds.
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCKER_STUB = ('#!/usr/bin/env bash\ncase "$1" in inspect) echo running;; '
               'port) echo "6080/tcp -> 127.0.0.1:1";; *) exit 0;; esac\n')
BLOCK, FIRST_BLOCK = 10, 21000


def scratch_dir() -> str:
    """Where suites keep temp data: tmpfs when it can run scripts, else the system temp.

    RAM-backed storage avoids the slow-disk SQLite stalls, but suites write
    executable docker stubs there, and a tmpfs mounted ``noexec`` (the default
    in containers) answers "Permission denied" to every one of them.
    """
    for base in ("/dev/shm", tempfile.gettempdir()):
        path = os.path.join(base, "tbrun")
        try:
            os.makedirs(path, exist_ok=True)
            probe = os.path.join(path, ".exec-probe")
            with open(probe, "w") as fh:
                fh.write("#!/bin/sh\nexit 0\n")
            os.chmod(probe, 0o755)
            if subprocess.run([probe]).returncode == 0:
                return path
        except OSError:
            continue
    return tempfile.gettempdir()


def listening() -> set[int]:
    out = subprocess.run(["ss", "-tln"], capture_output=True, text=True).stdout
    return {int(m) for m in re.findall(r":(\d+)\s", out)}


def free_blocks(n: int) -> list[int]:
    used, blocks, base = listening(), [], FIRST_BLOCK
    while len(blocks) < n:
        if not any(p in used for p in range(base, base + BLOCK)):
            blocks.append(base)
        base += BLOCK
    return blocks


def main() -> int:
    args = sys.argv[1:]
    kind = "fast" if "--fast" in args else "browser" if "--browser" in args else ""
    args = [a for a in args if a not in ("--fast", "--browser")]
    out = args.pop(0) if args and "/" in args[0] else tempfile.mkdtemp(prefix="tbrun-")
    only = args
    os.makedirs(out + "/logs", exist_ok=True)
    suites = [s for s in sorted(glob.glob(ROOT + "/tests/*.py"))
              if not os.path.basename(s).startswith("_")
              and os.path.basename(s) not in ("run_all.py", "journey_kit.py", "journey_report.py")]
    if only:
        suites = [s for s in suites if any(o in s for o in only)]
    if kind:
        def uses_browser(path):
            src = open(path, errors="replace").read()
            return "playwright" in src or "journey_kit" in src
        suites = [s for s in suites if uses_browser(s) == (kind == "browser")]
    tmp = scratch_dir()
    base_dir = out + "/base"
    os.makedirs(base_dir + "/bin", exist_ok=True)
    with open(base_dir + "/bin/docker", "w") as f:
        f.write(DOCKER_STUB)
    os.chmod(base_dir + "/bin/docker", 0o755)
    blocks = free_blocks(len(suites) + 1)
    base_port, blocks = blocks[0], blocks[1:]

    # A machine with no docker at all (a laptop, a bare CI image) would turn every sandbox
    # call into "docker CLI not found". Give suites the world they were written for: a
    # docker that is installed but has no daemon, so no container exists.
    shim = None
    if shutil.which("docker") is None:
        shim = base_dir + "/shim"
        os.makedirs(shim, exist_ok=True)
        with open(shim + "/docker", "w") as fh:
            fh.write('#!/bin/sh\necho "Cannot connect to the Docker daemon" >&2\nexit 1\n')
        os.chmod(shim + "/docker", 0o755)

    srv_env = dict(os.environ, PATH=base_dir + "/bin:" + os.environ["PATH"],
                   TROUBADOUR_ENV_FILE="", TROUBADOUR_DISK_FLOOR_GB="1",
                   TROUBADOUR_PORT=str(base_port), TROUBADOUR_DB_PATH=base_dir + "/d.db",
                   TROUBADOUR_SANDBOX_ROOT=base_dir + "/sand", TROUBADOUR_CRON_ENABLED="false",
                   TROUBADOUR_NIGHTLY_ENABLED="false", TROUBADOUR_SANDBOX_MODE="elastic",
                   TMPDIR=tmp)
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], cwd=ROOT, env=srv_env,
                           stdout=open(base_dir + "/server.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(120):
        time.sleep(0.25)
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{base_port}/", timeout=1)
            break
        except OSError:
            pass
    else:
        srv.kill()
        sys.exit("base server did not boot; see " + base_dir + "/server.log")
    print("base server on", base_port, "logs in", out, flush=True)

    def run(i: int):
        path = suites[i]
        name = os.path.basename(path)
        wants_base = bool(re.search(r"^\s*(from|import) _tbbase", open(path).read(), re.M))
        env = {k: v for k, v in os.environ.items() if not k.startswith("TROUBADOUR_")}
        env["TROUBADOUR_ENV_FILE"] = ""      # a developer's .env must not leak into a suite
        env["TROUBADOUR_DISK_FLOOR_GB"] = "1"   # the default 30 GB floor refuses a small CI disk
        # Private state by default: a suite that forgets to set its own paths
        # must never fall back to ./data (the real database) or the real roots.
        stem = f"{tmp}/{name[:-3]}"
        env.update(TROUBADOUR_DB_PATH=stem + ".db", TROUBADOUR_SANDBOX_ROOT=stem + "-sand",
                   TROUBADOUR_UPLOAD_ROOT=stem + "-up")
        env.update(TB_PORT=str(blocks[i]), TB_UI_PORT=str(blocks[i]),
                   TB_FAKE_PORT=str(blocks[i] + 5), TB_NOVNC_PORT=str(blocks[i] + 6), TB_DB=base_dir + "/d.db", TMPDIR=tmp)
        if shim:
            env["PATH"] = shim + ":" + env.get("PATH", "")
        if wants_base:
            env["TB_BASE"] = f"http://127.0.0.1:{base_port}"
        started = time.time()
        try:
            rc = subprocess.run([sys.executable, path], cwd=ROOT, env=env,
                                stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                                stdout=open(f"{out}/logs/{name}.log", "w"),
                                timeout=int(os.environ.get("SUITE_TIMEOUT", "600"))).returncode
        except subprocess.TimeoutExpired:
            rc = "TIMEOUT"
        return name, rc, time.time() - started

    total = {"pass": 0, "fail": 0, "skip": 0, "bad": 0}
    with ThreadPoolExecutor(max_workers=int(os.environ.get("J", "6"))) as pool:
        for name, rc, took in pool.map(run, range(len(suites))):
            lines = open(f"{out}/logs/{name}.log", errors="replace").read().splitlines()
            p = sum(l.startswith("PASS") for l in lines)
            f = sum(l.startswith("FAIL") for l in lines)
            k = sum(l.startswith("SKIP") for l in lines)
            total["pass"] += p
            total["fail"] += f
            total["skip"] += k
            total["bad"] += rc != 0
            print(f"{name:42} rc={rc} pass={p} fail={f} skip={k} {took:.0f}s", flush=True)
    srv.send_signal(signal.SIGTERM)
    print("DONE suites=%d pass=%d fail=%d skip=%d nonzero_rc=%d"
          % (len(suites), total["pass"], total["fail"], total["skip"], total["bad"]), flush=True)
    return 1 if total["fail"] or total["bad"] else 0


if __name__ == "__main__":
    sys.exit(main())
