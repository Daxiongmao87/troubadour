"""Signed delivery in elastic mode, including a stopped sandbox and retry."""
import hashlib
import hmac
import os
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
root = Path(tempfile.mkdtemp())
os.environ.update(TROUBADOUR_DB_PATH=str(root / "test.db"),
                  TROUBADOUR_SANDBOX_ROOT=str(root / "sand"),
                  TROUBADOUR_VAULT_PATH=str(root / "vault"),
                  TROUBADOUR_UPLOAD_ROOT=str(root / "uploads"),
                  TROUBADOUR_ANDROID_DIR=str(root / "android"),
                  TROUBADOUR_SANDBOX_MODE="elastic",
                  TROUBADOUR_CRON_ENABLED="false", TROUBADOUR_PROJECT_ENABLED="false",
                  TROUBADOUR_NIGHTLY_ENABLED="false", TROUBADOUR_HEARTBEAT_ENABLED="false",
                  TROUBADOUR_EVENT_PAYLOAD_BYTES="256", TROUBADOUR_EVENT_PENDING="2",
                  TROUBADOUR_EVENT_PER_MINUTE="1")
from fastapi.testclient import TestClient

from agentcore import client
from server.app import create_app
from server.deps import store, engine

uid = store.create_user("hook@example.org", "test-hook-pass")
other = store.create_user("peer@example.org", "test-hook-pass")
store.settings_put(uid, {"base_url": "http://f/v1", "api_key": "k", "model": "m",
                         "context_window": 24000, "vision": "off"})
store.claim_greeting(uid)
engine._cfg = lambda user: dict(store.settings_get(user), _engine=engine)
manager = engine.manager
manager.status = Mock(return_value="stopped")
manager.reconcile_limits = Mock()
manager.start = Mock()
manager._wait_ports = Mock(return_value={"6080": "6080"})
manager._info = Mock()
finished = threading.Event()
finish = store.event_finish


def record(user, run, status):
    finish(user, run, status)
    finished.set()


store.event_finish = record
client.chat = Mock(return_value={'content': '[notify: none]', 'tool_calls': [], 'usage': {}})
base = '/api/event-hooks'
with TestClient(create_app()) as http:
    assert http.post(base, json={"prompt": "watch"}).status_code == 401
    http.cookies.set("tb_session", store.new_session(uid))
    created = http.post(base, json={"prompt": "Assess release"})
    assert created.status_code == 201 and created.headers['cache-control'] == 'no-store'
    source = created.json()
    key, tid, path = source["key"], source["id"], source["path"]
    assert not store.trigger_owners()[uid] and uid not in store.local_trigger_owners()
    assert uid not in engine.triggers.servers
    assert key not in str(store.trigger_list(uid))
    http.cookies.clear()
    raw = b'{"release": "v2"}'

    def headers(event="alpha", data=raw):
        signed = f"{tid}\n{event}\n".encode() + data
        sig = hmac.new(key.encode(), signed, hashlib.sha256).hexdigest()
        return {"X-Troubadour-Event": event, "X-Troubadour-Signature": "sha256=" + sig}

    assert http.post(path, content=raw).status_code == 401
    assert http.post(path, content=raw + b' ', headers=headers()).status_code == 401
    changed = headers() | {"X-Troubadour-Event": "beta"}
    assert http.post(path, content=raw, headers=changed).status_code == 401
    assert http.post(path, content=b'[]', headers=headers(data=b'[]')).status_code == 400
    assert http.post(path, content=b'x'*257, headers=headers()).status_code == 413
    assert not manager.start.called and not client.chat.called
    print('PASS idle, missing signature, tampered body or ID, wrong shape and oversize')
    from server.storage.base import StoreError
    try:
        store.event_receive(uid, tid, key, "local", b'{"a": 1}', engine.triggers.policy)
    except StoreError:
        pass
    else:
        raise AssertionError("webhook key accepted as a local trigger capability")
    assert store._conn.execute("SELECT count(*) FROM trigger_events").fetchone()[0] == 0
    print('PASS webhook signing key is not a local trigger capability')
    accepted = http.post(path, content=raw, headers=headers())
    assert accepted.status_code == 202
    assert http.post(path, content=raw, headers=headers()).json() == accepted.json()
    assert finished.wait(30), store.trigger_list(uid)
    manager.start.assert_called_once_with(uid)
    client.chat.assert_called_once()
    assert store._conn.execute("SELECT status FROM trigger_events").fetchone()[0] == "done"
    assert http.post(path, content=raw, headers=headers("beta")).status_code == 429
    assert http.post(path, content=raw, headers=headers()).json() == accepted.json()
    assert uid not in engine.triggers.servers
    print('PASS signed delivery starts a stopped sandbox once, confirms retries and applies quotas')
    http.cookies.set("tb_session", store.new_session(other))
    assert http.delete(f"{base}/{tid}").status_code == 404
    http.cookies.clear()
    http.cookies.set("tb_session", store.new_session(uid))
    assert http.delete(f"{base}/{tid}").status_code == 200
    assert store.webhook_source(tid) is None
    assert http.post(path, content=raw, headers=headers()).status_code == 401
    print('PASS owner-only revocation and rejection after deletion')
