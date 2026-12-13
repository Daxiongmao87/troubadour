"""Exercise refusal and shutdown around actual event claims."""
import asyncio
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.db import Store
from server.engine import Engine
from server.trigger_runtime import Runtime, IntakePolicy


async def scenario(root):
    db = Store(root / 'db')
    uid = db.create_user('stop@example.org', 'test-pass')
    tid, cap = db.trigger_create(uid, 'Review a release')
    engine = Engine(db, Mock(), Mock())
    policy = IntakePolicy(512, 3, 4)
    runtime = Runtime(engine, policy)

    def send(key):
        return db.event_receive(uid, tid, cap, key, b'{}', policy)

    def outcome(run):
        return tuple(db._conn.execute("SELECT status,payload IS NULL FROM trigger_events WHERE run_id=?",
                                      (run,)).fetchone())

    first = send('first')
    chat = db.internal_channel(uid, f"Event run {first}")
    with patch.object(engine, "_start_turn", side_effect=RuntimeError("no thread")):
        await runtime.drain(uid)
    assert outcome(first) == ("queued", 0), outcome(first)
    assert not engine.is_busy(chat)
    print("PASS startup refusal preserves payload without recording an evaluation")
    engine._busy.add(chat)
    with patch.object(engine, "user_busy", return_value=False):
        await runtime.drain(uid)
    assert not engine._queue and outcome(first) == ("queued", 0)
    engine._release(chat)
    print("PASS busy chat cannot silently queue a duplicate turn")
    entered = threading.Event()
    proceed = threading.Event()
    claim = db.event_claim

    def pause_on_claim(*args, **kw):
        result = claim(*args, **kw)
        db.settings_put(uid, {"paused": True})
        return result

    with patch.object(db, "event_claim", pause_on_claim), patch.object(engine, "_start_turn") as start:
        await runtime.drain(uid)
        start.assert_not_called()
    assert outcome(first) == ("queued", 0) and not engine.is_busy(chat)
    db.settings_put(uid, {"paused": False})
    print("PASS pause during admission keeps the original event queued")

    def slow_claim(*args, **kw):
        result = claim(*args, **kw)
        entered.set()
        proceed.wait()
        return result

    with patch.object(db, 'event_claim', slow_claim), patch.object(engine, '_start_turn') as start:
        runtime.schedule(uid)
        try:
            assert await asyncio.to_thread(entered.wait, 10)
            closing = asyncio.create_task(runtime.close())
            await asyncio.sleep(0)
        finally:
            proceed.set()
        await closing
        start.assert_not_called()
    assert outcome(first) == ('queued', 0), outcome(first)
    print("PASS shutdown during claim returns unstarted work to queue")
    runtime = Runtime(engine, policy)
    second = send("second")
    started = threading.Event()
    with patch.object(engine, '_start_turn', side_effect=lambda *a, **k: started.set()):
        runtime.schedule(uid)
        assert await asyncio.to_thread(started.wait, 10)
        await runtime.close()
    assert outcome(first) == ('interrupted', 1)
    assert db.event_claim(uid)['run_id'] == second
    print("PASS shutdown after launch records interruption and unblocks the next run")


with tempfile.TemporaryDirectory() as folder:
    asyncio.run(scenario(Path(folder)))
