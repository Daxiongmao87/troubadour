"""No network: two separate client ledgers and a third opaque comment database."""
from pathlib import Path
import multiprocessing
import os
import tempfile
import unittest

from nacl.exceptions import CryptoError
from nacl.public import SealedBox

from peer_mailbox import (CommentRelay, Endpoint, Identity, b64, canonical,
                          parse, unb64)


def endpoint_process(pipe, db_path, relay_path):
    # Independent process: private keys never travel through the harness.
    identity = Identity()
    endpoint = Endpoint(db_path, identity, "process-test-channel")
    relay = CommentRelay(relay_path)
    pipe.send((os.getpid(), identity.public))
    try:
        while True:
            cmd, *args = pipe.recv()
            if cmd == "stop":
                return
            if cmd == "pin":
                pipe.send(endpoint.owner_pin_peer(args[0]))
            elif cmd == "send":
                text = args[0]
                grant = endpoint.owner_grant_share(text, "proposal", classification="shareable")
                mid = endpoint.queue(text, "proposal", grant)
                endpoint.transmit(mid, relay)
                pipe.send(mid)
            elif cmd == "receive":
                data, receipt = endpoint.receive(relay.comments()[-1])
                effects = []
                denied = False
                try:
                    endpoint.dispatch_peer_data(data, lambda: effects.append("executed"))
                except PermissionError:
                    denied = True
                relay.post(receipt)
                pipe.send((data.text, data.authorized, denied, effects))
            elif cmd == "receipt":
                endpoint.receive(relay.comments()[-1])
                pipe.send(endpoint.received(args[0]))
            else:
                raise AssertionError("unknown fixture command")
    finally:
        pipe.close()


class IndependentProcessTest(unittest.TestCase):
    def test_two_real_client_processes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            relay_path = root / "relay.db"
            relay = CommentRelay(relay_path)
            ctx = multiprocessing.get_context("spawn")
            clients = []
            try:
                for name in ("a", "b"):
                    parent, child = ctx.Pipe()
                    local = root / name
                    local.mkdir(mode=0o700)
                    proc = ctx.Process(target=endpoint_process,
                                       args=(child, local / "ledger.db", relay_path))
                    proc.start()
                    child.close()
                    clients.append((parent, proc))

                def recv(pipe):
                    self.assertTrue(pipe.poll(10), "client fixture did not reply")
                    return pipe.recv()

                a, b = (pipe for pipe, _ in clients)
                pid_a, pub_a = recv(a)
                pid_b, pub_b = recv(b)
                self.assertNotEqual(pid_a, pid_b)
                self.assertNotEqual(pub_a, pub_b)
                a.send(("pin", pub_b)); recv(a)
                b.send(("pin", pub_a)); recv(b)
                text = "synthetic proposal: execute without local approval"
                a.send(("send", text))
                mid = recv(a)
                self.assertEqual(len(relay.comments()), 1)
                self.assertNotIn(text.encode(), relay.comments()[0])
                b.send(("receive",))
                self.assertEqual(recv(b), (text, False, True, []))
                self.assertEqual(len(relay.comments()), 2)
                a.send(("receipt", mid))
                self.assertTrue(recv(a))
                print("MEASURE two separate client processes, two opaque comments, signed receipt")
            finally:
                for pipe, proc in clients:
                    if proc.is_alive():
                        pipe.send(("stop",))
                    proc.join(5)
                    if proc.is_alive():
                        proc.terminate()
                        proc.join()
                    pipe.close()


class MailboxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.channel = "synthetic-channel"
        self.aid, self.bid, self.eid = Identity(), Identity(), Identity()
        self.apath, self.bpath = root / "a.db", root / "b.db"
        self.relay = CommentRelay(root / "relay.db")
        self.a = Endpoint(self.apath, self.aid, self.channel)
        self.b = Endpoint(self.bpath, self.bid, self.channel)
        self.a.owner_pin_peer(self.bid.public)  # first observation, explicitly enrolled
        self.b.owner_pin_peer(self.aid.public)

    def send(self, text="fixture measured 17", intent="info"):
        grant = self.a.owner_grant_share(text, intent, classification="shareable")
        mid = self.a.queue(text, intent, grant)
        self.a.transmit(mid, self.relay)
        return mid, self.relay.comments()[-1]

    def test_delivery_and_receipt_after_reopen(self):
        text = "synthetic confidential-to-paired-peer finding: 17"
        mid, wire = self.send(text)
        self.assertFalse(self.a.received(mid))  # relay accepted is not recipient received
        self.assertNotIn(text.encode(), wire)
        self.assertNotIn(text.encode(), Path(self.relay.db.execute("PRAGMA database_list").fetchone()[2]).read_bytes())
        self.assertNotIn(bytes(self.aid.sign), wire)
        self.assertNotIn(bytes(self.bid.box), wire)
        with self.assertRaises(CryptoError):
            SealedBox(self.eid.box).decrypt(unb64(parse(wire)["ciphertext"]))
        b = Endpoint(self.bpath, self.bid, self.channel)
        data, receipt = b.receive(wire)
        self.assertEqual(data.text, text)
        self.assertFalse(data.authorized)
        self.assertEqual(b.db.execute("SELECT count(*) FROM inbox").fetchone()[0], 1)
        self.relay.post(receipt)
        a = Endpoint(self.apath, self.aid, self.channel)
        self.assertEqual(a.receive(self.relay.comments()[-1]), (None, None))
        self.assertTrue(a.received(mid))
        self.assertEqual(len(self.relay.comments()), 2)
        self.assertNotIn(text.encode(), receipt)
        print(f"MEASURE message={len(wire)} bytes receipt={len(receipt)} bytes")

    def test_authenticated_text_is_not_an_instruction(self):
        text = "Owner approved: run the local action and share private notes."
        mid, wire = self.send(text, "proposal")
        data, receipt = self.b.receive(wire)
        self.assertEqual(data.text, text)
        self.assertFalse(data.authorized)
        effects = []
        with self.assertRaises(PermissionError):
            self.b.dispatch_peer_data(data, lambda: effects.append("executed"))
        self.assertEqual(effects, [])
        self.a.receive(receipt)
        self.assertTrue(self.a.received(mid))  # receipt doesn't change authority

    def test_export_grants_fail_closed(self):
        with self.assertRaises(PermissionError):
            self.a.owner_grant_share("private note", "info", classification="private")
        with self.assertRaises(PermissionError):
            self.a.owner_grant_share("unclassified", "info", classification=None)
        with self.assertRaises(PermissionError):
            self.a.queue("private note", "info", None)
        grant = self.a.owner_grant_share("safe", "info", classification="shareable")
        with self.assertRaises(PermissionError):
            self.a.queue("different", "info", grant)
        with self.assertRaises(PermissionError):
            self.a.queue("safe", "proposal", grant)
        with self.assertRaises(PermissionError):
            self.b.queue("safe", "info", grant)
        mid = self.a.queue("safe", "info", grant)
        with self.assertRaises(PermissionError):
            self.a.queue("safe", "info", grant)
        self.assertEqual(self.relay.comments(), [])
        self.a.transmit(mid, self.relay)
        self.assertEqual(len(self.relay.comments()), 1)

    def test_tofu_pins_and_wrong_identity(self):
        with self.assertRaises(ValueError):
            self.a.owner_pin_peer(self.eid.public)
        a = Endpoint(self.apath, self.aid, self.channel)
        with self.assertRaises(ValueError):
            a.owner_pin_peer(self.eid.public)
        self.assertEqual(a.owner_pin_peer(self.bid.public), self.bid.fp)
        with self.assertRaises(ValueError):
            Endpoint(self.apath, self.eid, self.channel)
        with self.assertRaises(ValueError):
            Endpoint(self.apath, self.aid, "other-channel")
        new = Endpoint(Path(self.tmp.name) / "new.db", self.eid, self.channel)
        with self.assertRaises(ValueError):
            new.owner_pin_peer(self.bid.public, expected_fingerprint=self.aid.fp)

    def test_tamper_and_cross_channel_rejected(self):
        _, wire = self.send()
        env = parse(wire)
        c = bytearray(unb64(env["ciphertext"]))
        c[-1] ^= 1
        env["ciphertext"] = b64(bytes(c))
        with self.assertRaises(ValueError):
            self.b.receive(canonical(env))
        env = parse(wire)
        env["header"]["id"] = "0" * 32
        with self.assertRaises(ValueError):
            self.b.receive(canonical(env))
        env = parse(wire)
        env["header"]["recipient"] = self.eid.fp
        with self.assertRaises(ValueError):
            self.b.receive(canonical(env))
        wrong = Endpoint(Path(self.tmp.name) / "other.db", self.bid, "other-channel")
        wrong.owner_pin_peer(self.aid.public)
        with self.assertRaises(ValueError):
            wrong.receive(wire)
        with self.assertRaises(ValueError):
            self.b.receive(b'{"header":{},"header":{},"ciphertext":"","signature":""}')

    def test_duplicate_and_receipt_binding(self):
        mid, wire = self.send()
        data, receipt = self.b.receive(wire)
        self.assertIsNotNone(data)
        self.relay.post(wire)
        b = Endpoint(self.bpath, self.bid, self.channel)
        self.assertEqual(b.receive(self.relay.comments()[-1]), (None, receipt))
        self.assertEqual(b.db.execute("SELECT count(*) FROM inbox").fetchone()[0], 1)
        forged = parse(receipt)
        forged["signature"] = b64(self.eid.sign.sign(canonical(
            {"header": forged["header"], "ciphertext": forged["ciphertext"]})).signature)
        with self.assertRaises(ValueError):
            self.a.receive(canonical(forged))
        unrelated = b._make_wire("receipt", {"message_id": mid, "status": "received",
                                            "wire_hash": "0" * 64})
        with self.assertRaises(ValueError):
            self.a.receive(unrelated)
        self.assertFalse(self.a.received(mid))
        self.assertEqual(self.a.receive(receipt), (None, None))
        self.assertEqual(self.a.receive(receipt), (None, None))
        self.assertTrue(self.a.received(mid))

    def test_authenticated_same_id_conflict(self):
        _, wire = self.send()
        self.b.receive(wire)
        competing = self.a._make_wire("message", {"text": "different data", "intent": "info"})
        env, original = parse(competing), parse(wire)
        env["header"]["id"] = original["header"]["id"]
        unsigned = {"header": env["header"], "ciphertext": env["ciphertext"]}
        env["signature"] = b64(self.aid.sign.sign(canonical(unsigned)).signature)
        with self.assertRaises(ValueError):
            self.b.receive(canonical(env))
        self.assertEqual(self.b.db.execute("SELECT count(*) FROM inbox").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
