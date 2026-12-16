"""Enrollment choices and signed-offer transitions for automatic device updates."""
from pathlib import Path
import sys
import tempfile
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.db import Store
from server.node_broker import NodeBroker


def exercise(store):
    uid = store.create_user("update@example.test", "policy-test-account")

    def enroll(signed):
        entry = store.node_enroll_start("same-device", "test", "linux", "x86_64",
                                        capabilities={"signed_updates": signed})
        store.node_enroll_approve(uid, entry["user_code"])
        return store.node_enroll_poll(entry["enroll_id"], "same-device")["node_id"]

    nid = enroll(False)
    assert not store.node_policy(nid)["automatic"]
    assert enroll(True) == nid
    assert store.node_policy(nid)["automatic"]
    store.node_set_policy(uid, nid, False)
    assert enroll(True) == nid
    assert not store.node_policy(nid)["automatic"]
    print("PASS new signed enrollment preserves identity and explicit opt-out")

    broker = NodeBroker(store)
    broker._send_ws_async = Mock()
    ws = object()
    candidate = {"state": "available", "target": "a" * 64, "version": "1.1.0",
                 "notes": ""}
    broker.set_automatic(uid, nid, True)
    broker.register(nid, uid, ws)
    broker.release_offer(nid, ws, {"state": "unavailable"})
    assert store.node_policy(nid)["queued"]
    broker.reserve_node(uid, nid, "project:1")
    for _ in range(2):
        broker.release_offer(nid, ws, candidate)
        assert store.node_policy(nid)["queued"]
        assert not store.node_release_status(nid)
    broker._send_ws_async.assert_not_called()
    broker.release_node(nid, "project:1")
    broker.release_offer(nid, ws, candidate)
    broker.release_offer(nid, ws, candidate)
    broker._send_ws_async.assert_called_once_with(ws, {"type": "install_release", "target": candidate["target"]})
    assert not store.node_policy(nid)["queued"]
    assert store.node_release_status(nid)["phase"] == "installing"
    print("PASS offline, unavailable, repeated busy offers, then one dispatch at idle")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Store(str(Path(tmp) / "policy.db")))
