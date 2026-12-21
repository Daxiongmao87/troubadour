"""Transcription HTTP boundary with real sessions and a simulated sandbox."""
import base64
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
tmp = tempfile.TemporaryDirectory()
os.environ.update(TROUBADOUR_DB_PATH=tmp.name + "/store",
                  TROUBADOUR_SANDBOX_ROOT=tmp.name + "/sand",
                  TROUBADOUR_UPLOAD_ROOT=tmp.name + "/uploads",
                  TROUBADOUR_SANDBOX_MODE="elastic",
                  TROUBADOUR_CRON_ENABLED="false",
                  TROUBADOUR_NIGHTLY_ENABLED="false")
from server.app import app
from server.deps import manager, store


def check(label, ok):
    print("PASS" if ok else "FAIL", label)
    assert ok, label


client = TestClient(app)
email = "speech@example.test"
assert client.post("/api/register", json={"email": email, "password": "secret1"}).status_code == 201
uid = store.get_user_by_email(email)["id"]
chat = store.chat_create(uid, "recordings")["id"]
path = Path(tmp.name, "uploads", "recording.wav")
path.write_bytes(b"recording")
aid = store.attachment_add(uid, chat, path.name, "audio/wav", 9, path.name)["id"]
url = f"/api/chats/{chat}/attachments/{aid}/transcribe"
check("requires a session", TestClient(app).post(url).status_code == 401)
entered, release = Event(), Event()


def run(user_id, cmd, stdin):
    assert user_id == uid and base64.b64decode(stdin) == path.read_bytes()
    assert "transcribe.py" in cmd and path.name not in cmd
    check("guest bounds the transcription pipeline before the host deadline",
          cmd.startswith("exec /usr/bin/timeout --kill-after=2s 115s bash -o pipefail -c ")
          and "base64 -d |" in cmd)
    entered.set()
    assert release.wait(10)
    return {"rc": 0, "out": '{"text":"Please read."}'}


with patch.object(manager, "ensure") as ensure, patch.object(manager, "run", side_effect=run) as worker:
    check("draft refused", client.post(url).status_code == 404)
    store.events_append(chat, "user_message", {"attachments": [{"id": aid}]})
    other = TestClient(app)
    assert other.post("/api/register", json={"email": "other@example.test", "password": "secret1"}).status_code == 201
    check("foreign recording refused", other.post(url).status_code == 404)
    store.settings_put(uid, {"paused": True})
    check("pause respected", client.post(url).status_code == 409)
    store.settings_put(uid, {"paused": False})
    ensure.assert_not_called()
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(client.post, url)
        try:
            check("worker entered", entered.wait(10))
            check("second request refused before loading", client.post(url).status_code == 429)
        finally:
            release.set()
        response = first.result()
    check("only one job", worker.call_count == 1 and ensure.call_count == 1)
    check("uncached result", response.status_code == 200 and
          response.json()["untrusted_transcript"] == "Please read." and
          "no-store" in response.headers["cache-control"])
    worker.side_effect = None
    for rc, status in [(75, 429), (127, 503), (124, 504), (1, 422)]:
        worker.return_value = {"rc": rc, "err": "private"}
        response = client.post(url)
        check("status " + str(status), response.status_code == status and "private" not in response.text)
