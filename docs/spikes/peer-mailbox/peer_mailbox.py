"""Offline #630 spike: two identities, opaque comment relay, local grant boundary.

Not a production adapter. No network, credentials, tool execution or automatic
agent turns. The owner-only methods stand in for a future authenticated UI.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import uuid

from nacl.exceptions import BadSignatureError, CryptoError
from nacl.public import PrivateKey, PublicKey, SealedBox
from nacl.signing import SigningKey, VerifyKey


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def b64(data):
    return base64.b64encode(data).decode("ascii")


def unb64(text):
    if not isinstance(text, str):
        raise ValueError("not base64 text")
    return base64.b64decode(text, validate=True)


def unique_object(pairs):
    obj = {}
    for key, val in pairs:
        if key in obj:
            raise ValueError("duplicate field")
        obj[key] = val
    return obj


def parse(data):
    def invalid_constant(_):
        raise ValueError("non-finite JSON")
    obj = json.loads(data, object_pairs_hook=unique_object, parse_constant=invalid_constant)
    if not isinstance(obj, dict):
        raise ValueError("expected JSON object")
    return obj


def fields(obj, expected):
    if not isinstance(obj, dict) or set(obj) != set(expected):
        raise ValueError("incorrect schema")


def fingerprint(record):
    fields(record, ("v", "sign", "box"))
    if type(record["v"]) is not int or record["v"] != 1:
        raise ValueError("unknown key version")
    VerifyKey(unb64(record["sign"]))
    PublicKey(unb64(record["box"]))
    return digest(canonical(record))


def valid_id(val):
    return isinstance(val, str) and re.fullmatch(r"[0-9a-f]{32}", val) is not None


class Identity:
    def __init__(self):
        self.sign = SigningKey.generate()
        self.box = PrivateKey.generate()

    @property
    def public(self):
        return {"v": 1, "sign": b64(bytes(self.sign.verify_key)),
                "box": b64(bytes(self.box.public_key))}

    @property
    def fp(self):
        return fingerprint(self.public)


class CommentRelay:
    """Stand-in for the remote issue-comment collection. Stores opaque bytes.

    Intentionally editable/replayable by the test, since a real relay is
    untrusted. No private key, plaintext, or authority state lives here.
    """
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS comments (id INTEGER PRIMARY KEY, body BLOB NOT NULL)")
        self.db.commit()

    def post(self, wire):
        with self.db:
            return self.db.execute("INSERT INTO comments(body) VALUES (?)", (wire,)).lastrowid

    def comments(self):
        return [r[0] for r in self.db.execute("SELECT body FROM comments ORDER BY id")]


@dataclass(frozen=True)
class Received:
    sender: str
    message_id: str
    text: str
    intent: str
    # An authenticated peer proposal is not an owner authorization.
    authorized: bool = False


class Endpoint:
    """One local identity and ledger. The fixture owns the local directory.

    A production host must protect keys and state, authenticate the owner
    methods, and isolate them from agent/tool input. This class is deliberately
    not wired into Troubadour's runtime.
    """
    def __init__(self, path: Path, identity: Identity, channel: str):
        self.identity = identity
        self.channel = channel
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS local (channel TEXT PRIMARY KEY, fp TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS pins (
                channel TEXT PRIMARY KEY, fp TEXT NOT NULL, record BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS grants (
                nonce TEXT PRIMARY KEY, recipient TEXT NOT NULL, body_hash TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS inbox (
                sender TEXT NOT NULL, id TEXT NOT NULL, wire_hash TEXT NOT NULL,
                payload BLOB NOT NULL, receipt BLOB NOT NULL, PRIMARY KEY(sender,id));
            CREATE TABLE IF NOT EXISTS outbox (
                id TEXT PRIMARY KEY, recipient TEXT NOT NULL, wire BLOB NOT NULL,
                wire_hash TEXT NOT NULL, received INTEGER NOT NULL DEFAULT 0);
        """)
        row = self.db.execute("SELECT channel,fp FROM local").fetchone()
        if row and (row["fp"] != identity.fp or row["channel"] != channel):
            raise ValueError("local identity/channel mismatch")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO local VALUES (?,?)", (channel, identity.fp))

    def owner_pin_peer(self, record, expected_fingerprint=None):
        fp = fingerprint(record)
        if fp == self.identity.fp:
            raise ValueError("cannot pair with self")
        if expected_fingerprint is not None and fp != expected_fingerprint:
            raise ValueError("fingerprint mismatch")
        old = self.db.execute("SELECT fp FROM pins WHERE channel=?", (self.channel,)).fetchone()
        if old and old["fp"] != fp:
            raise ValueError("pinned identity changed; owner re-enrollment required")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO pins VALUES (?,?,?)",
                            (self.channel, fp, canonical(record)))
        return fp

    def _peer(self):
        row = self.db.execute("SELECT fp,record FROM pins WHERE channel=?", (self.channel,)).fetchone()
        if not row:
            raise PermissionError("owner has not enrolled a peer")
        return row["fp"], parse(row["record"])

    @staticmethod
    def _message(text, intent):
        if not isinstance(text, str) or not text or intent not in ("info", "proposal", "reply"):
            raise ValueError("invalid peer-message data")
        return {"text": text, "intent": intent}

    def owner_grant_share(self, text, intent, *, classification):
        """Fixture's privileged owner path; default/private data cannot cross."""
        if classification != "shareable":
            raise PermissionError("private/unclassified data cannot be exported")
        fp, _ = self._peer()
        nonce = uuid.uuid4().hex
        with self.db:
            self.db.execute("INSERT INTO grants VALUES (?,?,?)",
                            (nonce, fp, digest(canonical(self._message(text, intent)))))
        return nonce

    def _make_wire(self, kind, payload):
        fp, peer = self._peer()
        header = {"protocol": "tb-peer-spike", "v": 1, "channel": self.channel, "id": uuid.uuid4().hex,
                  "sender": self.identity.fp, "recipient": fp, "kind": kind}
        cipher = SealedBox(PublicKey(unb64(peer["box"]))).encrypt(canonical(payload))
        unsigned = {"header": header, "ciphertext": b64(cipher)}
        return canonical({**unsigned, "signature": b64(self.identity.sign.sign(canonical(unsigned)).signature)})

    def queue(self, text, intent, grant):
        payload = self._message(text, intent)
        fp, _ = self._peer()
        with self.db:
            use = self.db.execute("DELETE FROM grants WHERE nonce=? AND recipient=? AND body_hash=?",
                                  (grant, fp, digest(canonical(payload))))
            if use.rowcount != 1:
                raise PermissionError("exact local owner share grant required")
            wire = self._make_wire("message", payload)
            mid = parse(wire)["header"]["id"]
            self.db.execute("INSERT INTO outbox(id,recipient,wire,wire_hash) VALUES (?,?,?,?)",
                            (mid, fp, wire, digest(wire)))
        return mid

    def transmit(self, mid, relay):
        row = self.db.execute("SELECT wire FROM outbox WHERE id=?", (mid,)).fetchone()
        if not row:
            raise ValueError("unknown pending message")
        return relay.post(row["wire"])  # retry sends the exact envelope, never re-executes

    def receive(self, wire):
        envelope = parse(wire)
        fields(envelope, ("header", "ciphertext", "signature"))
        h = envelope["header"]
        if not isinstance(h, dict):
            raise ValueError("invalid header")
        fields(h, ("protocol", "v", "channel", "id", "sender", "recipient", "kind"))
        peer_fp, peer = self._peer()
        if (h["protocol"] != "tb-peer-spike" or type(h["v"]) is not int
                or h["v"] != 1 or h["channel"] != self.channel
                or h["recipient"] != self.identity.fp or h["sender"] != peer_fp
                or not valid_id(h["id"]) or h["kind"] not in ("message", "receipt")):
            raise ValueError("wrong version, channel, peer, recipient or kind")
        unsigned = {"header": h, "ciphertext": envelope["ciphertext"]}
        try:
            VerifyKey(unb64(peer["sign"])).verify(canonical(unsigned), unb64(envelope["signature"]))
            payload = parse(SealedBox(self.identity.box).decrypt(unb64(envelope["ciphertext"])))
        except (BadSignatureError, CryptoError) as exc:
            raise ValueError("signature/decryption failed") from exc
        wire_hash = digest(canonical(envelope))
        if h["kind"] == "receipt":
            fields(payload, ("message_id", "status", "wire_hash"))
            if not valid_id(payload["message_id"]) or payload["status"] != "received":
                raise ValueError("invalid receipt")
            with self.db:
                result = self.db.execute(
                    "UPDATE outbox SET received=1 WHERE id=? AND recipient=? AND wire_hash=?",
                    (payload["message_id"], peer_fp, payload["wire_hash"]))
                if result.rowcount != 1:
                    raise ValueError("receipt not bound to this outbox message")
            return None, None  # no receipt-of-receipt

        fields(payload, ("text", "intent"))
        self._message(payload["text"], payload["intent"])
        with self.db:
            old = self.db.execute("SELECT wire_hash,receipt FROM inbox WHERE sender=? AND id=?",
                                  (peer_fp, h["id"])).fetchone()
            if old:
                if old["wire_hash"] != wire_hash:
                    raise ValueError("conflicting message ID")
                return None, old["receipt"]  # no repeat delivery; resend same receipt
            receipt = self._make_wire("receipt", {"message_id": h["id"], "status": "received",
                                                 "wire_hash": wire_hash})
            self.db.execute("INSERT INTO inbox VALUES (?,?,?,?,?)",
                            (peer_fp, h["id"], wire_hash, canonical(payload), receipt))
        return Received(peer_fp, h["id"], payload["text"], payload["intent"]), receipt

    def received(self, mid):
        row = self.db.execute("SELECT received FROM outbox WHERE id=?", (mid,)).fetchone()
        return bool(row and row["received"])

    @staticmethod
    def dispatch_peer_data(_data, _action):
        """The peer-message path has no authority to execute a local action.

        A future host may present a proposal to its own owner, through the
        existing approval mechanism. This prototype never grants execution.
        """
        raise PermissionError("peer data cannot authorize local execution")
