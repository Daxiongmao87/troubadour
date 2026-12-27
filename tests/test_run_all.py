"""Regression checks for run_all.wait_for_base: an HTTP answer must not be
accepted from a neighbour's server when our own base server failed to bind.

Each check prints PASS/FAIL; TOTAL and the exit status follow the suite
convention. No browser, no real server.
"""
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_all


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def _stranger():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _fake(script, log_path):
    with open(log_path, "w") as log:
        return subprocess.Popen([sys.executable, "-c", script], stdout=log,
                                stderr=subprocess.STDOUT)


def _check_bind_error_returns_bind():
    stranger, port = _stranger()
    log_path = os.path.join(tempfile.mkdtemp(prefix="runall-test-"), "server.log")
    script = (
        "import sys\n"
        f"print('[Errno 98] error while attempting to bind on address "
        f"('0.0.0.0', {port}): address already in use', flush=True)\n"
        "sys.exit(1)\n")
    srv = _fake(script, log_path)
    try:
        result = run_all.wait_for_base(srv, port, log_path, timeout=10)
        return result == "bind", f"wait_for_base returned {result!r}"
    finally:
        stranger.shutdown()
        if srv.poll() is None:
            srv.kill()


def _check_running_line_accepts_answer():
    stranger, port = _stranger()
    log_path = os.path.join(tempfile.mkdtemp(prefix="runall-test-"), "server.log")
    script = (
        "import time\n"
        f"print('INFO:     Uvicorn running on http://0.0.0.0:{port} "
        "(Press CTRL+C to quit)', flush=True)\n"
        "time.sleep(30)\n")
    srv = _fake(script, log_path)
    try:
        result = run_all.wait_for_base(srv, port, log_path, timeout=10)
        return result is True, f"wait_for_base returned {result!r}"
    finally:
        if srv.poll() is None:
            srv.kill()
        srv.wait()
        stranger.shutdown()


def _check_running_line_nondefault_bind():
    stranger, port = _stranger()
    log_path = os.path.join(tempfile.mkdtemp(prefix="runall-test-"), "server.log")
    script = (
        "import time\n"
        f"print('INFO:     Uvicorn running on http://127.0.0.1:{port} "
        "(Press CTRL+C to quit)', flush=True)\n"
        "time.sleep(30)\n")
    srv = _fake(script, log_path)
    try:
        try:
            result = run_all.wait_for_base(srv, port, log_path, timeout=10)
        except SystemExit as exc:
            return False, f"SystemExit: {exc}"
        return result is True, f"wait_for_base returned {result!r}"
    finally:
        if srv.poll() is None:
            srv.kill()
        srv.wait()
        stranger.shutdown()


def _check_clean_exit_exits():
    log_path = os.path.join(tempfile.mkdtemp(prefix="runall-test-"), "server.log")
    srv = _fake("import sys; sys.exit(3)", log_path)
    try:
        run_all.wait_for_base(srv, 1, log_path, timeout=10)
        return False, "wait_for_base returned without exiting"
    except SystemExit as exc:
        return True, f"SystemExit: {exc}"
    finally:
        if srv.poll() is None:
            srv.kill()


CHECKS = [
    ("bind failure with a stranger answering returns 'bind'",
     _check_bind_error_returns_bind),
    ("live process plus its own running line accepts the answer",
     _check_running_line_accepts_answer),
    ("live process plus a non-default bind running line accepts the answer",
     _check_running_line_nondefault_bind),
    ("clean exit without a bind error exits loudly", _check_clean_exit_exits),
]

failed = 0
for name, check in CHECKS:
    try:
        ok, detail = check()
    except Exception as exc:  # a check that crashes is a failure, not a hang
        ok, detail = False, f"raised {type(exc).__name__}: {exc}"
    print(f"{'PASS' if ok else 'FAIL'} wait_for_base {name} [{detail}]")
    failed += not ok
print(f"TOTAL {len(CHECKS)} FAIL {failed}")
sys.exit(1 if failed else 0)
