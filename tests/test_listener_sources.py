"""Deterministic SSE/poll and lifecycle checks. No public server or real container."""
import asyncio
import io
import json
import runpy
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server import listener_runtime
from server.db import Store
from server.storage.base import StoreError
from server.storage.listeners import source_fields

worker = runpy.run_path(str(ROOT / 'scripts/troubadour-listener'))
events, consume, watch = (worker[k] for k in ('events', 'consume', 'watch'))
raw = b': note\r\nid: release-1\r\ndata: {"version":\r\ndata: 1}\r\n\r\nid: pending\ndata: {}\n'
assert list(events(io.BytesIO(raw), 256)) == [('release-1', b'{"version":\n1}')]
assert list(events(io.BytesIO(b':' + b'x' * 512 + b'\nid: a\ndata: {}\n\n'), 2)) == [('a', b'{}')]
print('PASS multiline SSE, comments and incomplete trailing event')
for bad in (b'data: {}\n\n', b'id: test\ndata: {"very":"long"}\n\n'):
    try:
        list(events(io.BytesIO(bad), 5))
    except ValueError:
        continue
    raise AssertionError('expected missing ID or oversized event to fail')
for source in ({'url': 'file:///not-a-source', 'mode': 'sse'},
               {'url': 'https://test.invalid', 'mode': 'poll'},
               {'url': 'https://test.invalid/?token=hidden', 'mode': 'sse'}):
    try:
        source_fields(source)
    except StoreError:
        continue
    raise AssertionError('expected invalid source to fail')
print('PASS explicit source and interval required, credentials excluded')


def delivery(root):
    send = Mock()
    spec = dict(id=1, mode='sse', url='https://test.invalid/source', budget=256, timeout=17)
    with patch.dict(consume.__globals__, {'submit': send}):
        consume(spec, root, io.BytesIO(raw))
        assert send.call_args.args[2] == 'release-1'
        with patch('http.client.HTTPSConnection') as conn:
            conn.return_value.getresponse.side_effect = ConnectionError
            try:
                watch(spec, root)
            except ConnectionError:
                pass
            assert conn.return_value.request.call_args.kwargs['headers']['Last-Event-ID'] == 'release-1'
            assert conn.call_args.kwargs['timeout'] == 17
        print('PASS SSE restart sends the acknowledged ID')
        spec.update(id=2, mode='poll', interval=60)
        send.reset_mock()
        for item in (b'{"v":1}', b'{"v": 1}', b'{"v":2}', b'{"v":1}'):
            consume(spec, root, io.BytesIO(item))
        first_ids = [c.args[2] for c in send.call_args_list]
        assert len(first_ids) == 2 and len(set(first_ids)) == 2
        # Returning to an earlier state must use a fresh event ID so the agent
        # wakes again; the semantic digest still suppresses whitespace/key-order
        # duplicates.
        (root / '.source-2').unlink()
        send.reset_mock()
        consume(spec, root, io.BytesIO(b'{"v":1}'))
        consume(spec, root, io.BytesIO(b'{"v":1}'))
        consume(spec, root, io.BytesIO(b'{"v":2}'))
        consume(spec, root, io.BytesIO(b'{"v":1}'))
        second_ids = [c.args[2] for c in send.call_args_list]
        assert len(second_ids) == 2 and len(set(second_ids)) == 2
        # Reordered keys with the same state do not send.
        spec2 = dict(spec, id=22)
        send.reset_mock()
        consume(spec2, root, io.BytesIO(b'{"v":1,"w":2}'))
        consume(spec2, root, io.BytesIO(b'{"w":2,"v":1}'))
        assert send.call_count == 0
        consume(spec2, root, io.BytesIO(b'{"v":2,"w":2}'))
        assert send.call_count == 1
        send.side_effect = ConnectionError
        try:
            consume(spec, root, io.BytesIO(b'{"v":3}'))
        except ConnectionError:
            pass
        pending = json.loads((root / '.source-2').read_text())
        assert pending['pending'] == '{"v":3}'
        send.side_effect = None
        with patch('http.client.HTTPSConnection', side_effect=ConnectionError):
            try:
                watch(spec, root)
            except ConnectionError:
                pass
        assert send.call_args_list[-2] == send.call_args_list[-1]
        assert 'pending' not in json.loads((root / '.source-2').read_text())
        print('PASS baseline, semantic equality, change and reversion, unconfirmed retry after restart')


def sse_timeout_paths(root):
    spec = dict(id=3, mode='sse', url='https://test.invalid/source', budget=256, timeout=17)
    with patch('http.client.HTTPSConnection') as conn:
        conn.return_value.request.side_effect = TimeoutError
        try:
            watch(spec, root)
        except TimeoutError:
            pass
        else:
            raise AssertionError('SSE connect timeout must be retryable, not a clean close')
    # Once a 200 stream has started, an idle read timeout is a clean close.
    class Stream(io.BytesIO):
        def __init__(self, raw):
            super().__init__(raw)
            self.timeout = False

        def read1(self, *args):
            if not self.timeout:
                self.timeout = True
                raise TimeoutError
            return super().read1(*args)
    try:
        consume(spec, root, Stream(b''))
    except Exception as exc:
        raise AssertionError(f'clean stream timeout should return, got {exc!r}')
    print('PASS SSE connect timeout retries while stream read timeout closes cleanly')


def unconfirmed_delivery(root):
    import socket
    cap = root / '.trigger-9'
    cap.write_text('cap')
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(root / '.troubadour-events'))
    srv.listen(1)
    import threading
    def serve():
        conn, _ = srv.accept()
        while conn.recv(4096):
            pass
        conn.close()
        srv.close()
    threading.Thread(target=serve, daemon=True).start()
    pending = runpy.run_path(str(ROOT / 'scripts/troubadour-listener'))
    try:
        pending['submit'](root, 9, 'evt', b'{}')
    except pending['DeliveryUnconfirmed']:
        assert not issubclass(pending['DeliveryUnconfirmed'], ValueError)
        print('PASS missing receipt is a retryable DeliveryUnconfirmed, not poison')
    else:
        raise AssertionError('expected DeliveryUnconfirmed')


class Child:
    def __init__(self):
        self.stdin = self
        self.closed = asyncio.Event()
        self.ready = asyncio.Event()
        self.exit_code = 0

    def write(self, data):
        self.spec = json.loads(data)

    async def drain(self):
        self.ready.set()

    def close(self):
        self.closed.set()

    async def wait(self):
        await self.closed.wait()
        return self.exit_code


async def lifecycle(root):
    db = Store(root / 'test.db')
    uid = db.create_user('local@example.org', 'listener-test-password')
    tid, _ = db.trigger_create(uid, 'report releases')
    db.listener_add(uid, tid, dict(mode='sse', url='https://test.invalid/stream'))
    db = Store(root / 'test.db')
    assert db.listener_active(uid)

    async def bind(user):
        assert user == uid

    runtime = SimpleNamespace(store=db, engine=SimpleNamespace(manager=object()), bind=bind,
                              policy=SimpleNamespace(payload_bytes=512))
    supervisor = listener_runtime.Listeners(runtime)
    children = []

    async def launch(manager, user):
        assert user == uid
        children.append(Child())
        return children[-1]

    async def sync():
        await supervisor.sync()
        await asyncio.sleep(0)
        await children[-1].ready.wait()

    with patch.object(listener_runtime, 'launch', launch):
        await sync()
        await sync()
        assert len(children) == 1 and children[0].spec['mode'] == 'sse'
        db.trigger_update(uid, tid, active=False)
        await supervisor.sync()
        assert not db.listener_active(uid) and children[0].closed.is_set()
        db.trigger_update(uid, tid, active=True)
        await sync()
        children[-1].exit_code = 1
        children[-1].close()
        await supervisor.live[tid]
        delayed = db.listener_sources()[tid]['retry_at']
        assert delayed > 0
        with patch.object(listener_runtime.time, 'time', return_value=delayed - 1):
            await supervisor.sync()
            assert len(children) == 2
        with patch.object(listener_runtime.time, 'time', return_value=delayed + 1):
            await sync()
            assert len(children) == 3
        db.trigger_update(uid, tid, active=False)
        db.trigger_update(uid, tid, active=True)
        assert db.listener_sources()[tid]['retry_at'] == 0
        # Repeated failures cannot overflow SQLite's signed integer retry_at.
        for _ in range(80):
            db.listener_log(tid, 'disconnected', 30)
        assert db.listener_sources()[tid]['retry_at'] < 2**63
        # A clean SSE close resets failures instead of escalating backoff.
        db.listener_log(tid, 'closed', 30)
        assert db.listener_sources()[tid]['failures'] == 0
        assert db.listener_sources()[tid]['retry_at'] == 0
        # A confirmed delivery resets the failure count and retry delay.
        uid_cap = db.trigger_create(uid, 'reset backoff')
        cap_tid, cap = uid_cap
        db.listener_add(uid, cap_tid, dict(mode='poll', url='https://test.invalid/p', interval=30))
        db.listener_log(cap_tid, 'disconnected', 30)
        assert db.listener_sources()[cap_tid]['failures'] == 1
        from server.storage.triggers import IntakePolicy
        db.event_receive(uid, cap_tid, cap, 'evt', b'{"a":1}', IntakePolicy(256, 4, 4))
        assert db.listener_sources()[cap_tid]['failures'] == 0 and db.listener_sources()[cap_tid]['retry_at'] == 0
        db.trigger_delete(uid, cap_tid)
        # A poison event exit code 2 dead-letters the listener until resume/edit.
        children[-1].exit_code = 2
        children[-1].close()
        await supervisor.live[tid]
        assert tid not in db.listener_sources()
        listed = next(t for t in db.trigger_list(uid) if t['id'] == tid)
        assert listed['rejected'] == 1 and listed['last_listener_event'] == 'rejected'
        with patch.object(listener_runtime, 'launch', launch):
            await supervisor.sync()
            assert len(children) == 3  # no new child for rejected source
        db.trigger_update(uid, tid, active=False)
        db.trigger_update(uid, tid, active=True)
        assert not db.listener_sources()[tid]['rejected']
        with patch.object(listener_runtime, 'launch', launch):
            await sync()
        assert len(children) == 4
        db.settings_put(uid, {'paused': True})
        await supervisor.sync()
        assert children[-1].closed.is_set() and not db.listener_active(uid)
        db.trigger_delete(uid, tid)
        assert not db.listener_sources()
        assert not db._conn.execute("SELECT 1 FROM listener_log").fetchone()
        await supervisor.close()
        print('PASS reopened definition, one child, pause/resume, restart delay, account pause and deletion')


with tempfile.TemporaryDirectory() as folder:
    delivery(Path(folder))
    sse_timeout_paths(Path(folder))
    unconfirmed_delivery(Path(folder))
    asyncio.run(lifecycle(Path(folder)))
