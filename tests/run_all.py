"""Run every suite in tests/ in isolation, in parallel, and summarise.

    python3 tests/run_all.py [--fast | --browser] [OUTDIR] [name-substring ...]

``--fast`` runs only the suites that need no browser (what a laptop without
Playwright can run, and CI's quick job); ``--browser`` only the ones that drive
Chromium. Neither flag: everything.

What it guarantees, because each of these once produced a "failure" that was
the harness and not the product:

* **Docker on PATH stays stubbed.** ``inspect`` says running, ``port`` answers, ``version``
  says ``troubadour-test-stub``. CI opts into two isolated checks with
  TB_TEST_DESKTOP_IMAGE (local image ID) and TB_TEST_MISSING_DESKTOP=1.
  Without those fixtures the two checks report their environment skips.
* **A private base server.** Suites that drive a running server (the ones
  importing ``_tbbase``) get ``TB_BASE`` pointing at a throwaway server with
  its own DB, sandbox root and a docker stub that answers ``inspect`` and
  ``port``. They never see the live :8123 service. Suites that boot their own
  server (e2e among them) get no ``TB_BASE``. The base server proves it is
  ours before any suite runs: ``wait_for_base`` only accepts an HTTP answer
  while the process is alive and its log shows no bind error, and a bind
  failure retries on the next free block instead of borrowing a neighbour's
  server. The block scan starts at a random offset so concurrent runners do
  not all try the same first block.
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
Environment: ``J`` parallel jobs (default 6), ``SUITE_TIMEOUT`` seconds, ``RETRIES`` (default 0;
CI uses 1): rerun a failed suite once, alone, and report a pass-on-retry loudly.
"""
from __future__ import annotations

import json
import os
import random
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCKER_STUB = ('#!/usr/bin/env bash\ncase "$1" in inspect) echo running;; '
               'port) echo "6080/tcp -> 127.0.0.1:1";; '
               'version) echo troubadour-test-stub;; *) exit 0;; esac\n')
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


def fail_name(line: str) -> str:
    """The name of the check a ``FAIL`` line reports: the text before its first colon.

    Suites print ``FAIL name: detail``; the detail carries measured values that move
    from run to run, the name does not. scripts/ci_gate.py compares these names with
    the failures main already has.
    """
    rest = line[4:].strip()
    return rest.split(":", 1)[0].strip()[:160] or "(unnamed)"


def free_blocks(n: int, start: int = FIRST_BLOCK) -> list[int]:
    used, blocks, base = listening(), [], start
    while len(blocks) < n:
        if not any(p in used for p in range(base, base + BLOCK)):
            blocks.append(base)
        base += BLOCK
    return blocks


def attempt_result(rc, counts):
    """Only exit status and counts belong in public evidence, never raw log text."""
    passed, failed, skipped = counts
    if rc == "TIMEOUT":
        status = "inconclusive"
    elif rc != 0 or failed:
        status = "fail"
    elif passed:
        status = "pass"
    else:
        status = "not-run" if skipped else "inconclusive"
    return {"rc": rc, "pass": passed, "fail": failed, "skip": skipped, "status": status}


def write_journeys(sha, out):
    """Write OUT/journeys.json from this run's isolated coverage; return refused lines."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import _journey_evidence as journey_evidence
    report, broken = journey_evidence.report(sha, os.path.join(out, "coverage.jsonl"))
    with open(os.path.join(out, "journeys.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1, sort_keys=True)
    return broken


def suite_evidence(attempts):
    """A recovered failure stays visible even if the last exit was successful."""
    status = attempts[-1]["status"]
    if len(attempts) > 1 and status == "pass":
        status = "flaky"
    return {"status": status, "attempts": attempts}


def checkout_sha():
    try:
        result = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT,
                                capture_output=True, text=True)
    except FileNotFoundError:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def run_suite(path, env, log, timeout):
    """Give this attempt its own process group so a timeout frees its ports."""
    with subprocess.Popen([sys.executable, path], cwd=ROOT, env=env,
                          stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                          stdout=log, start_new_session=True) as proc:
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass  # exited between wait and kill
            else:
                proc.kill()
            proc.wait()
            return "TIMEOUT"


def reported_attempt(attempts):
    """Index of the last result that could settle the original failure."""
    for i in reversed(range(len(attempts))):
        row = attempts[i]
        if row["rc"] != 0 or row["fail"] or row["pass"]:
            return i
    return 0


BIND_ERRORS = ("address already in use", "Errno 98", "Error binding")


def _log_has_bind_error(log_path) -> bool:
    try:
        with open(log_path, errors="replace") as fh:
            return any(marker in fh.read() for marker in BIND_ERRORS)
    except OSError:
        return False


def _log_shows_running(log_path, port) -> bool:
    """Uvicorn prints this only after it has bound the port, so it proves the
    log's process owns the socket, unlike an HTTP answer, which a neighbour's
    server on the same port gives too. The bind address is whatever
    TROUBADOUR_BIND the child inherited (0.0.0.0 by default), so match the
    port, not the host."""
    try:
        with open(log_path, errors="replace") as fh:
            return re.search(r"Uvicorn running on http://\S+:" + re.escape(str(port))
                             + r"(?:\s|$)", fh.read()) is not None
    except OSError:
        return False


def wait_for_base(srv, port, log_path, timeout=120):
    """Wait for our own base server: True when it answers, "bind" when it failed
    to bind (the caller retries on another block), and exit on any other startup
    failure. An HTTP answer alone proves nothing: a concurrent runner's server on
    the same port answers too, and can answer while our process is still
    importing, before its bind attempt fails. The answer only counts once the
    process is alive, its log shows no bind error, and the log shows this
    process bound the port. A fresh database on busy storage can take over
    30s to initialize."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if srv.poll() is not None:
            if _log_has_bind_error(log_path):
                return "bind"
            sys.exit(f"base server exited before readiness (rc={srv.returncode}); see {log_path}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1):
                if (srv.poll() is None and not _log_has_bind_error(log_path)
                        and _log_shows_running(log_path, port)):
                    return True
                if _log_has_bind_error(log_path):
                    return "bind"
        except OSError:
            pass
        time.sleep(0.25)
    srv.kill()
    srv.wait()
    sys.exit(f"base server did not boot within {timeout}s; see {log_path}")


def main() -> int:
    sha = checkout_sha()
    args = sys.argv[1:]
    kind = "fast" if "--fast" in args else "browser" if "--browser" in args else ""
    args = [a for a in args if a not in ("--fast", "--browser")]
    out = args.pop(0) if args and "/" in args[0] else tempfile.mkdtemp(prefix="tbrun-")
    only = args
    os.makedirs(out + "/logs", exist_ok=True)
    journeys = kind in ("browser", "")
    if journeys and os.path.exists(out + "/coverage.jsonl"):
        os.remove(out + "/coverage.jsonl")
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    from ci_gate import suite_names
    suites = [os.path.join(ROOT, "tests", name) for name in suite_names(kind)]
    if only:
        suites = [s for s in suites if any(o in s for o in only)]
    tmp = scratch_dir()
    base_dir = out + "/base"
    os.makedirs(base_dir + "/bin", exist_ok=True)
    with open(base_dir + "/bin/docker", "w") as f:
        f.write(DOCKER_STUB)
    os.chmod(base_dir + "/bin/docker", 0o755)
    # Start the scan at a random offset so concurrent runners do not all try the
    # same first block; a bind failure retries on the next candidate below.
    MAX_BASE_ATTEMPTS = 8
    base_start = FIRST_BLOCK + random.SystemRandom().randrange(0, 200) * BLOCK
    candidates = free_blocks(len(suites) + 1 + MAX_BASE_ATTEMPTS, start=base_start)
    srv = None
    for base_index, base_port in enumerate(candidates[:MAX_BASE_ATTEMPTS]):
        srv_env = dict(os.environ, PATH=base_dir + "/bin:" + os.environ["PATH"],
                       TROUBADOUR_ENV_FILE="", TROUBADOUR_DISK_FLOOR_GB="1", DISK_FLOOR_GB="1",
                       TROUBADOUR_PORT=str(base_port), TROUBADOUR_DB_PATH=base_dir + "/d.db",
                       TROUBADOUR_SEARCH="off",       # no suite reaches real search engines
                       TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS="127.0.0.1,localhost",  # test fake_llm listens on loopback
                       TROUBADOUR_SANDBOX_ROOT=base_dir + "/sand", TROUBADOUR_CRON_ENABLED="false",
                       TROUBADOUR_NIGHTLY_ENABLED="false", TROUBADOUR_SANDBOX_MODE="elastic",
                       TMPDIR=tmp)
        server_log = base_dir + "/server.log"
        with open(server_log, "w") as log:
            srv = subprocess.Popen([sys.executable, "-m", "server.main"], cwd=ROOT,
                                   env=srv_env, stdout=log, stderr=subprocess.STDOUT)
        if wait_for_base(srv, base_port, server_log) is True:
            break
        if srv.poll() is None:
            srv.kill()
            srv.wait()
        print(f"base server failed to bind on {base_port}; trying next block", flush=True)
    else:
        sys.exit(f"base server failed to bind on {MAX_BASE_ATTEMPTS} port blocks; see {server_log}")
    blocks = candidates[base_index + 1: base_index + 1 + len(suites)]
    print("base server on", base_port, "logs in", out, flush=True)

    def log_path(name, attempt):
        suffix = "" if attempt == 1 else ".retry" if attempt == 2 else f".retry{attempt - 1}"
        return f"{out}/logs/{name}{suffix}.log"

    def run(i: int, attempt: int = 1):
        path = suites[i]
        name = os.path.basename(path)
        wants_base = bool(re.search(r"^\s*(from|import) _tbbase", open(path).read(), re.M))
        env = {k: v for k, v in os.environ.items() if not k.startswith("TROUBADOUR_")}
        env["TROUBADOUR_ENV_FILE"] = ""      # a developer's .env must not leak into a suite
        env["TROUBADOUR_SEARCH"] = "off"     # suites that test search turn it on in-process
        env["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"  # fake_llm listens on loopback
        # the default 30 GB floor refuses a small CI disk (the manager reads the bare name)
        env["TROUBADOUR_DISK_FLOOR_GB"] = env["DISK_FLOOR_GB"] = "1"
        # Private state by default: a suite that forgets to set its own paths
        # must never fall back to ./data (the real database) or the real roots.
        stem = f"{tmp}/{name[:-3]}"
        env.update(TROUBADOUR_DB_PATH=stem + ".db", TROUBADOUR_SANDBOX_ROOT=stem + "-sand",
                   TROUBADOUR_UPLOAD_ROOT=stem + "-up")
        env.update(TB_PORT=str(blocks[i]), TB_UI_PORT=str(blocks[i]),
                   TB_FAKE_PORT=str(blocks[i] + 5), TB_NOVNC_PORT=str(blocks[i] + 6), TB_DB=base_dir + "/d.db", TMPDIR=tmp)
        env["JOURNEY_ATTEMPT"] = str(attempt)
        if journeys:
            env["JOURNEY_COVERAGE"] = out + "/coverage.jsonl"
        # Keep the stub first on PATH: a turn that ensures a sandbox would create
        # real containers for throwaway accounts (the live host once ended up with 912).
        env["PATH"] = base_dir + "/bin:" + env.get("PATH", "")
        if wants_base:
            env["TB_BASE"] = f"http://127.0.0.1:{base_port}"
        started = time.time()
        with open(log_path(name, attempt), "w") as log:
            from _desktop_fixture import desktop_fixture
            try:
                with desktop_fixture(name, env):
                    rc = run_suite(path, env, log, int(os.environ.get("SUITE_TIMEOUT", "600")))
            except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
                print(f"FAIL suite setup or execution: {exc}", file=log)
                rc = 1
        return name, rc, time.time() - started

    def log_lines(name: str, attempt: int):
        with open(log_path(name, attempt), errors="replace") as log:
            return log.read().splitlines()

    def tally(name: str, attempt: int):
        lines = log_lines(name, attempt)
        return tuple(sum(l.startswith(tag) for l in lines) for tag in ("PASS", "FAIL", "SKIP"))

    with ThreadPoolExecutor(max_workers=int(os.environ.get("J", "6"))) as pool:
        results = list(pool.map(run, range(len(suites))))

    # RETRIES=1 (CI): a suite that failed gets one more run, alone. A pass on the retry is
    # reported as such, loudly, and still counts as a pass: the browser and timing suites
    # are sensitive to a shared, loaded runner, and the rerun separates "flaky under load"
    # from "broken". Locally the default is 0: you want the truth the first time.
    retries = int(os.environ.get("RETRIES", "0"))
    flaky: list[str] = []
    final = []
    record: dict[str, dict] = {}   # results.json: what scripts/ci_gate.py compares with main
    evidence = {}
    for i, (name, rc, took) in enumerate(results):
        attempts = [attempt_result(rc, tally(name, 1))]
        note = ""
        if rc != 0 and retries > 0:
            note = " (still failing after retry)"
            for attempt in range(2, retries + 2):
                _, rc2, took2 = run(i, attempt)
                took += took2
                attempts.append(attempt_result(rc2, tally(name, attempt)))
                if attempts[-1]["status"] == "pass":
                    flaky.append(name)
                    note = f" (passed on retry; first run: fail={attempts[0]['fail']})"
                    break
        evidence[name] = suite_evidence(attempts)
        index = reported_attempt(attempts)
        result = attempts[index]
        p, f, k = result["pass"], result["fail"], result["skip"]
        final.append((name, result["rc"], (p, f, k), took, note))
        record[name] = {"rc": result["rc"], "pass": p, "fail": f, "skip": k,
                        "failed": sorted({fail_name(line) for line in log_lines(name, index + 1)
                                          if line.startswith("FAIL")}) if f else []}

    total = {"pass": 0, "fail": 0, "skip": 0, "bad": 0}
    for name, rc, (p, f, k), took, note in final:
        total["pass"] += p
        total["fail"] += f
        total["skip"] += k
        total["bad"] += rc != 0
        print(f"{name:42} rc={rc} pass={p} fail={f} skip={k} {took:.0f}s{note}", flush=True)
    if flaky:
        print("PASSED ONLY ON RETRY (flaky under load, fix these): " + ", ".join(flaky), flush=True)
    with open(out + "/results.json", "w") as fh:
        json.dump({"sha": sha, "kind": kind or "all", "suites": record}, fh, indent=1, sort_keys=True)
    with open(out + "/evidence.json", "w") as fh:
        json.dump({"sha": sha, "kind": kind or "all", "suites": evidence}, fh, indent=1, sort_keys=True)
    broken: list[int] = []
    if journeys:
        broken = write_journeys(sha, out)
        if broken:
            print(f"FAIL journey evidence refused malformed or foreign-commit lines {broken}", flush=True)
    srv.send_signal(signal.SIGTERM)
    print("DONE suites=%d pass=%d fail=%d skip=%d nonzero_rc=%d"
          % (len(suites), total["pass"], total["fail"], total["skip"], total["bad"]), flush=True)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        if not sha or sha != os.environ.get("GITHUB_SHA") or not evidence:
            print("FAIL missing suites or checkout does not match GITHUB_SHA")
            return 1
    return 1 if total["fail"] or total["bad"] or broken else 0


if __name__ == "__main__":
    sys.exit(main())
