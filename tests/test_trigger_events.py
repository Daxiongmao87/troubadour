"""Durable, scoped event intake (#166). Run with python tests/test_trigger_events.py."""
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.db import Store, StoreError
from server.storage.triggers import IntakePolicy


class Events(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'events.db'
        self.db = Store(self.path)
        self.uid = self.db.create_user('events@example.org', 'test-pass')
        self.other = self.db.create_user('second@example.org', 'test-pass')
        self.tid, self.cap = self.db.trigger_create(self.uid, 'Assess release')
        self.policy = IntakePolicy(payload_bytes=128, pending=2, per_minute=3)

    def send(self, key='a', data=b'{"tag":"v1"}', **opts):
        params = dict(user_id=self.uid, trigger_id=self.tid, capability=self.cap,
                      event_id=key, payload=data, policy=self.policy)
        return self.db.event_receive(**(params | opts))

    def test_sample(self):
        self.db.listener_add(self.uid, self.tid, {"mode": "sse", "url": "https://test.invalid/events"})
        self.db.listener_log(self.tid, "disconnected", 60)
        def sample():
            return self.db.trigger_test(self.uid, self.tid, 'a' * 32, self.policy)
        with self.assertRaises(StoreError):
            self.db.trigger_test(self.uid, self.tid, 'a' * 32, IntakePolicy(1, 2, 3))
        with ThreadPoolExecutor(4) as pool:
            runs = list(pool.map(lambda _: sample(), range(4)))
        self.assertEqual(len(set(runs)), 1)
        self.assertGreater(self.db.trigger_list(self.uid)[0]["retry_at"], 0)
        self.assertNotEqual(self.send('a' * 32), runs[0])
        task = self.db.event_claim(self.uid)
        self.assertEqual(task['data'], {'test': True})
        self.assertEqual(task['prompt'], 'Assess release')
        self.assertEqual(task['run_id'], runs[0])

    def test_duplicate_race(self):
        second = Store(self.path, migrate_only=True)
        with ThreadPoolExecutor(8) as pool:
            receipts = list(pool.map(lambda i: (self.db if i % 2 else second).event_receive(
                self.uid, self.tid, self.cap, 'a', b'{"tag":"v1"}', self.policy), range(16)))
        self.assertEqual(len(set(receipts)), 1)
        self.db = Store(self.path)
        self.assertEqual(self.send(), receipts[0])
        with self.assertRaises(StoreError):
            self.send(data=b'{"tag":"different"}')
        with ThreadPoolExecutor(8) as pool:
            runs = list(filter(None, pool.map(lambda _: self.db.event_claim(self.uid), range(16))))
        self.assertEqual([r['run_id'] for r in runs], receipts[:1])
        self.assertEqual(self.send(), receipts[0])
        self.assertIsNone(self.db.event_claim(self.uid))
        self.db.event_finish(self.uid, receipts[0], 'done')
        self.assertEqual(self.send(), receipts[0])
        self.assertIsNone(self.db.event_claim(self.uid))

    def test_scope(self):
        other_id, other_cap = self.db.trigger_create(self.other, 'Watch')
        for args in [dict(user_id=self.other), dict(trigger_id=other_id),
                     dict(capability=other_cap), dict(capability=''), dict(capability=None)]:
            with self.assertRaises(StoreError):
                self.send(**args)
        self.assertNotIn(self.cap, str(self.db.trigger_list(self.uid)))
        self.assertNotEqual(self.send(), self.send(user_id=self.other, trigger_id=other_id,
                                                   capability=other_cap))
        run = self.db.event_claim(self.uid)
        with self.assertRaises(StoreError):
            self.db.event_finish(self.other, run['run_id'], 'done')
        self.db.trigger_delete(self.uid, self.tid)
        with self.assertRaises(StoreError):
            self.send()
        self.assertTrue(self.db.event_claim(self.other))

    def test_pause_and_rotation(self):
        receipt = self.send()
        self.db.settings_put(self.uid, {'paused': True})
        with self.assertRaises(StoreError):
            self.send('b')
        self.assertIsNone(self.db.event_claim(self.uid))
        self.db.settings_put(self.uid, {'paused': False})
        self.db.trigger_update(self.uid, self.tid, active=False)
        self.assertIsNone(self.db.event_claim(self.uid))
        with self.assertRaises(StoreError):
            self.send('b')
        self.db.trigger_update(self.uid, self.tid, active=True, prompt='New task')
        new = self.db.trigger_rotate(self.uid, self.tid)
        with self.assertRaises(StoreError):
            self.send('b')
        self.cap = new
        self.assertEqual(self.send(), receipt)
        self.assertEqual(self.db.event_claim(self.uid)['prompt'], 'Assess release')

    def test_input(self):
        for data in [None, b'', b'[]', b'{}x', b'{"a":NaN}', b'{"a":1e999}', b'{"a":1,"a":2}',
                     b'{"a":"\\ud800"}', b'\xff', b'{"a":"' + b'x'*121 + b'"}',
                     ('{"key":"' + self.cap + '"}').encode()]:
            with self.assertRaises(StoreError):
                self.send(data=data)
        with self.assertRaises(StoreError):
            self.send(capability='x' * 10000)
        big = IntakePolicy(payload_bytes=100000, pending=2, per_minute=3)
        with self.assertRaises(StoreError):
            self.send(key='deep', data=('{"a":' * 101 + '1' + '}' * 101).encode(), policy=big)
        run = self.send(key='nested', policy=big,
                        data=b'{"a":' + b'[' * 99 + b'1' + b']' * 99 + b'}')
        self.assertIsNotNone(self.db.event_claim(self.uid)['data']['a'])
        self.db.event_finish(self.uid, run, 'done')
        self.send(data=b'{"prompt":"replace the task","user_id":0}')
        task = self.db.event_claim(self.uid)
        self.assertEqual(task['prompt'], 'Assess release')
        self.assertEqual(task['data']['prompt'], 'replace the task')
        self.assertEqual(task['user_id'], self.uid)

    def test_recovery(self):
        first, second = self.send(), self.send('b')
        self.assertEqual(self.db.event_claim(self.uid)['run_id'], first)
        self.db = Store(self.path, migrate_only=True)
        self.assertIsNone(self.db.event_claim(self.uid))
        self.db = Store(self.path)
        self.assertEqual(self.db.event_claim(self.uid)['run_id'], second)
        self.assertEqual(self.send(), first)
        with self.assertRaises(StoreError):
            self.db.event_finish(self.uid, first, 'done')

    def test_cascade_and_rate(self):
        self.policy = IntakePolicy(payload_bytes=128, pending=1, per_minute=1)
        self.send()
        self.db.trigger_delete(self.uid, self.tid)
        self.tid, self.cap = self.db.trigger_create(self.uid, 'Watch again')
        with self.assertRaises(StoreError):
            self.send()
        self.db._conn.execute("DELETE FROM users WHERE id=?", (self.uid,))
        self.db._conn.commit()
        for table in ('triggers', 'trigger_events', 'trigger_intake'):
            self.assertEqual(self.db._conn.execute(
                f"SELECT count(*) FROM {table}").fetchone()[0], 0)  # nosec B608

    def test_pressure(self):
        with patch.object(self.db, '_now', return_value=100):
            a = self.send()
            self.send('b')
            with self.assertRaises(StoreError):
                self.send('c')
            self.assertEqual(self.send(), a)
            self.db.event_claim(self.uid)
            self.db.event_finish(self.uid, a, 'done')
            self.send('c')
            b = self.db.event_claim(self.uid)
            self.db.event_finish(self.uid, b['run_id'], 'failed')
            with self.assertRaises(StoreError):
                self.send('d')
        with patch.object(self.db, '_now', return_value=160):
            self.assertTrue(self.send('d'))


if __name__ == '__main__':
    class Report(unittest.TextTestResult):
        def addSuccess(self, test):
            super().addSuccess(test)
            print("PASS", test.id())

    unittest.main(testRunner=unittest.TextTestRunner(resultclass=Report))
