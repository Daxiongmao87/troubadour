"""Write fence: the #110 review-triage tests, round 6 (#97).

Round 6 (chatgpt-codex-connector 05:50:10Z on #110, Codex P2):

* a turn admitted just before the fence activates can fail before its
  main loop -- no model configured, or the sandbox will not start --
  and the stored ``error`` report then raises ``WriteFencedError``
  itself. Both pre-loop paths did ``emit`` then ``_release`` then
  ``return`` outside any try/finally, so the refusal skipped the
  release and the chat stayed busy forever after the fence lifted.
  The pre-loop error report now falls back to the transient
  ``write_fenced`` frame when the stored row is refused, and the
  release runs in a ``finally`` even when the report itself fails
  (``_emit_error_or_fenced`` in server/engine_events.py, used by
  ``_run_turn``'s missing-model and sandbox-ensure paths and by
  ``_copy_to_sandbox``'s per-attachment failure report, which had
  the same strand).

Shares the harness helpers of tests/test_write_fence_review110.py.
The core fence tests live in tests/test_write_fence.py.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

from server import write_fence  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402
import test_write_fence_review110 as _r110  # noqa: E402

_live_fence_pid = _r110._live_fence_pid
_UnsupportedPlatform = _r110._UnsupportedPlatform
_set_fence = _r110._set_fence
_RecordingHub = _r110._RecordingHub

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail[:160]}]" if detail else ""))


def _run(fn) -> None:
    """Run one test, recording an unsupported-platform skip instead of
    failing when the live-fence pid stand-in is unavailable
    (#110 review, round 7; the guard lives in _r110)."""
    try:
        fn()
    except _UnsupportedPlatform as exc:
        check(f"SKIP {fn.__name__}: {exc}", True)


class _FailingSandbox:
    """A sandbox manager whose startup always fails."""

    def ensure(self, uid):
        raise RuntimeError("sandbox boom")


@contextlib.contextmanager
def _engine_fixture(email: str, *, manager=None, fenced: bool = False,
                    settings: dict | None = None):
    """A real Store + Engine on a temp DB, fenced when asked.

    Yields ``(store, uid, cid, hub, eng)`` with the chat already
    claimed busy, as a turn admitted just before the fence would be.
    ``settings`` are applied before the fence goes up: a fenced
    ``settings_put`` is itself refused.
    """
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r6-"))
    upd_dir = tmp / "updates"
    upd_dir.mkdir()
    db_path = tmp / "troubadour.db"
    old_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
    live = _live_fence_pid()
    try:
        store = Store(str(db_path))
        uid = store.create_user(email, "password-123456")
        cid = store.chat_create(uid, "Fence chat")["id"]
        hub = _RecordingHub()
        eng = Engine(store, manager if manager is not None else object(),
                     hub)
        if settings:
            store.settings_put(uid, settings)
        if fenced:
            _set_fence(upd_dir, "job-r6", live.pid)
        eng._busy.add(cid)
        eng._stops[cid] = threading.Event()
        yield store, uid, cid, hub, eng
    finally:
        live.terminate()
        try:
            live.wait(timeout=5)
        except subprocess.TimeoutExpired:
            live.kill()
        write_fence.release_write_fence()
        if old_dir is None:
            os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
        else:
            os.environ["TROUBADOUR_UPDATE_DIR"] = old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def _fenced_frames(hub) -> list[dict]:
    return [f for f in hub.frames if f.get("type") == "write_fenced"]


def test_fenced_missing_model_releases_claim() -> None:
    """#110 review, round 6 (engine.py, Codex P2): a turn admitted just
    before the fence, with no model configured, reports the missing
    model with a stored ``error`` -- refused while fenced -- and must
    still release the busy claim, telling the user transiently."""
    with _engine_fixture("r6-nomodel@example.com", fenced=True) as \
            (store, uid, cid, hub, eng):
        raised = None
        try:
            eng._run_turn(uid, cid, "hello")
        except Exception as exc:  # noqa: BLE001 - the bug raises here
            raised = exc
        check("fenced missing-model turn does not raise",
              raised is None, repr(raised))
        check("fenced missing-model turn releases the busy claim",
              not eng.is_busy(cid), f"busy={eng.is_busy(cid)}")
        refused = _fenced_frames(hub)
        check("fenced missing-model turn gets one write_fenced frame",
              len(refused) == 1,
              f"types={[f.get('type') for f in hub.frames]}")
        if refused:
            p = refused[0].get("payload") or {}
            check("turn refusal carries no queued flag",
                  p.get("queued") is not True, f"payload={p}")
            check("refusal explains the pause and the retry",
                  "Retry" in (p.get("text") or "")
                  and int(p.get("retry_after_s") or 0) > 0,
                  f"payload={p}")
        check("no error row is stored for the refused report",
              store.events_after(cid, 0) == [],
              f"stored={[e['type'] for e in store.events_after(cid, 0)]}")


def test_fenced_sandbox_failure_releases_claim() -> None:
    """#110 review, round 6 (engine.py, Codex P2): the same strand on
    the sandbox-startup-failure path -- the ``error`` report is refused
    while fenced, so the release must run anyway."""
    with _engine_fixture("r6-sandbox@example.com",
                         manager=_FailingSandbox(),
                         fenced=True,
                         settings={"base_url": "http://127.0.0.1:9/v1",
                                   "model": "m", "context_window": 4096,
                                   "vision": "off"}) as \
            (store, uid, cid, hub, eng):
        raised = None
        try:
            eng._run_turn(uid, cid, "hello")
        except Exception as exc:  # noqa: BLE001 - the bug raises here
            raised = exc
        check("fenced sandbox-failure turn does not raise",
              raised is None, repr(raised))
        check("fenced sandbox-failure turn releases the busy claim",
              not eng.is_busy(cid), f"busy={eng.is_busy(cid)}")
        refused = _fenced_frames(hub)
        check("fenced sandbox-failure turn gets one write_fenced frame",
              len(refused) == 1,
              f"types={[f.get('type') for f in hub.frames]}")
        if refused:
            check("turn refusal carries no queued flag",
                  (refused[0].get("payload") or {}).get("queued") is not True,
                  f"payload={refused[0].get('payload')}")
        check("no error row is stored for the refused report",
              store.events_after(cid, 0) == [],
              f"stored={[e['type'] for e in store.events_after(cid, 0)]}")


def test_unfenced_missing_model_reports_stored_error() -> None:
    """Control: with no fence the missing-model path still reports a
    stored ``error`` (not a transient frame) and releases the claim."""
    with _engine_fixture("r6-nomodel-ok@example.com") as \
            (store, uid, cid, hub, eng):
        raised = None
        try:
            eng._run_turn(uid, cid, "hello")
        except Exception as exc:  # noqa: BLE001
            raised = exc
        check("unfenced missing-model turn does not raise",
              raised is None, repr(raised))
        check("unfenced missing-model turn releases the busy claim",
              not eng.is_busy(cid), f"busy={eng.is_busy(cid)}")
        stored = [e["type"] for e in store.events_after(cid, 0)]
        check("unfenced missing-model turn stores an error event",
              stored == ["error"], f"stored={stored}")
        check("unfenced missing-model turn emits no write_fenced frame",
              not _fenced_frames(hub),
              f"types={[f.get('type') for f in hub.frames]}")


def test_unfenced_sandbox_failure_reports_stored_error() -> None:
    """Control: with no fence the sandbox-failure path still reports a
    stored ``error`` naming the failure, and releases the claim."""
    with _engine_fixture("r6-sandbox-ok@example.com",
                         manager=_FailingSandbox(),
                         settings={"base_url": "http://127.0.0.1:9/v1",
                                   "model": "m", "context_window": 4096,
                                   "vision": "off"}) as \
            (store, uid, cid, hub, eng):
        raised = None
        try:
            eng._run_turn(uid, cid, "hello")
        except Exception as exc:  # noqa: BLE001
            raised = exc
        check("unfenced sandbox-failure turn does not raise",
              raised is None, repr(raised))
        check("unfenced sandbox-failure turn releases the busy claim",
              not eng.is_busy(cid), f"busy={eng.is_busy(cid)}")
        stored = store.events_after(cid, 0)
        check("unfenced sandbox-failure turn stores an error event",
              [e["type"] for e in stored] == ["error"],
              f"stored={[e['type'] for e in stored]}")
        if stored:
            check("stored error names the sandbox failure",
                  "sandbox could not start" in
                  (stored[0]["payload"] or {}).get("text", "").lower(),
                  f"payload={stored[0]['payload']}")
        check("unfenced sandbox-failure turn emits no write_fenced frame",
              not _fenced_frames(hub),
              f"types={[f.get('type') for f in hub.frames]}")


def main() -> int:
    _run(test_fenced_missing_model_releases_claim)
    _run(test_fenced_sandbox_failure_releases_claim)
    _run(test_unfenced_missing_model_reports_stored_error)
    _run(test_unfenced_sandbox_failure_reports_stored_error)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
