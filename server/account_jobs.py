"""One background job per account at a time, each on its own thread.

The server's loops (nightly, heartbeat) serve every account in turn. Their model
calls now wait out a failing endpoint with backoff for up to an hour
(agentcore/client.py), so running one account's job inline on the loop held
every account behind it: one account with a dead endpoint stopped the Feed of
all the others. Here a loop only starts the job; the job runs on its own
thread, and an account never has two of the same job running.
"""
from __future__ import annotations

import logging
import threading

log = logging.getLogger("troubadour.jobs")

_running: set = set()
_lock = threading.Lock()


#: At most this many account jobs run at once; the rest wait for a later tick.
#: A loop visits every account each tick, and most have nothing to do, but a
#: thread per account per tick (hundreds) is what exhausted file handles.
MAX_RUNNING = 6


def spawn(kind: str, user_id: int, fn, *args, wait: bool = False) -> bool:
    """Run ``fn(*args)`` for this account unless a ``kind`` job of the same
    account is still running, or MAX_RUNNING jobs already are (it is simply
    tried again on the loop's next tick). Returns True when it started
    (``wait`` runs it inline, for tests)."""
    key = (kind, user_id)
    with _lock:
        if key in _running or len(_running) >= MAX_RUNNING:
            return False
        _running.add(key)

    def run():
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 - one account's job must not kill the loop
            log.warning("%s job failed for account %s", kind, user_id, exc_info=True)
        finally:
            with _lock:
                _running.discard(key)

    if wait:
        run()
    else:
        threading.Thread(target=run, name=f"tb-{kind}-{user_id}", daemon=True).start()
    return True


def running(kind: str, user_id: int) -> bool:
    with _lock:
        return (kind, user_id) in _running
