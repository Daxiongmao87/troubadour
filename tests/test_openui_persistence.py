"""Integration tests for OpenUI persistence, history replay, reconnect, export, and legacy card compatibility (#179)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    suffix = f" {str(detail)[:160]}" if detail else ""
    print(f"{'PASS' if ok else 'FAIL'} {name}{suffix}")


MIXED_RAW = (
    "Summary before inline UI.\r\n"
    "```openui\r\n"
    'root = Card([Text("Status 🌒"), Row([Metric("Checks", "12"), Progress("Build", 85)]), Button("Ask", "Check build")])\r\n'
    "```\r\n"
    "Closing line."
)
INTERRUPTED_RAW = 'Interrupted turn\n```openui\nroot = Card([Text("Unclosed string'


def test_store_reconnect_and_legacy_isolation() -> None:
    with tempfile.TemporaryDirectory(prefix="tb-openui-179-") as tmp:
        root = Path(tmp)
        db_path = root / "chat.db"
        os.environ.update(
            TROUBADOUR_ENV_FILE="",
            TROUBADOUR_DB_PATH=str(db_path),
            TROUBADOUR_SANDBOX_ROOT=str(root / "sand"),
            TROUBADOUR_UPLOAD_ROOT=str(root / "up"),
            TROUBADOUR_CRON_ENABLED="false",
            TROUBADOUR_NIGHTLY_ENABLED="false",
            TROUBADOUR_DISK_FLOOR_GB="1",
            DISK_FLOOR_GB="1",
        )
        from fastapi.testclient import TestClient
        from agentcore import cards
        from server import deps
        from server.app import app
        from server.db import Store

        store = Store(str(db_path))
        deps.store = store
        deps.engine.store = store
        # Avoid spinning up a real model turn when settling a legacy card action.
        orig_submit = deps.engine.submit_user_message
        submitted: list[tuple] = []
        deps.engine.submit_user_message = lambda *a, **kw: submitted.append((a, kw))
        try:
            uid = store.create_user("openui179@example.test", "secret-pass-123")
            tok = store.new_session(uid)
            chat_id = store.chat_create(uid, "Persistence #179")["id"]

            # 1. Emit legacy v1 card alongside inline OpenUI assistant messages.
            legacy_spec = {
                "version": 1,
                "title": "Legacy status card",
                "components": [
                    {"type": "stat", "label": "Mode", "value": "Legacy v1"},
                    {"type": "table", "columns": ["Item", "State"], "rows": [["Cards", "Intact"]]},
                    {"type": "button", "label": "Confirm", "style": "primary",
                     "action": {"type": "send", "message": "Confirmed"}},
                ],
            }
            emitted_ok, emit_err = cards.emit_card(
                uid, {"spec": legacy_spec}, store,
                lambda t, p: store.events_append(chat_id, t, p),
            )
            check("legacy v1 card emits cleanly alongside OpenUI protocol",
                  emitted_ok, str(emit_err))

            # Persist closed multi-line CRLF/Unicode OpenUI text and interrupted unclosed OpenUI text.
            store.events_append(chat_id, "assistant_message", {"text": MIXED_RAW})
            store.events_append(chat_id, "assistant_message", {"text": INTERRUPTED_RAW})
            store.events_append(chat_id, "interrupted", {"reason": "user_stop"})

            # Close and reopen SQLite from disk to verify byte-for-byte persistence.
            store._conn.close()
            reopened = Store(str(db_path))
            deps.store = reopened
            deps.engine.store = reopened
            events = reopened.events_after(chat_id, 0)
            assistants = [e for e in events if e["type"] == "assistant_message"]
            legacy_ev = next(e for e in events if e["type"] == "card")
            check("persisted OpenUI raw text survives SQLite reopen byte-for-byte without synthetic closures",
                  len(assistants) == 2
                  and assistants[0]["payload"]["text"].encode("utf-8") == MIXED_RAW.encode("utf-8")
                  and assistants[1]["payload"]["text"].encode("utf-8") == INTERRUPTED_RAW.encode("utf-8")
                  and 'Unclosed string")' not in assistants[1]["payload"]["text"],
                  f"count={len(assistants)}")

            # 2. Server-side authorization: legacy card settles once (200 then 409),
            # while inline OpenUI assistant_message seq is refused (404).
            client = TestClient(app)
            client.cookies.set("tb_session", tok)

            r_forged = client.post(
                f"/api/chats/{chat_id}/card_action",
                json={"card_seq": assistants[0]["seq"], "action_label": "Ask"},
            )
            check("inline OpenUI assistant_message seq cannot claim legacy card_action route",
                  r_forged.status_code == 404, f"status={r_forged.status_code}")

            r_ok = client.post(
                f"/api/chats/{chat_id}/card_action",
                json={"card_seq": legacy_ev["seq"], "action_label": "Confirm"},
            )
            r_dup = client.post(
                f"/api/chats/{chat_id}/card_action",
                json={"card_seq": legacy_ev["seq"], "action_label": "Confirm"},
            )
            check("legacy card_action settles once (200) and refuses duplicate submit (409)",
                  r_ok.status_code == 200 and r_dup.status_code == 409 and len(submitted) == 1,
                  f"first={r_ok.status_code} dup={r_dup.status_code} submitted={len(submitted)}")

            # 3. Live WS reconnect: mid-stream stream_snapshot carries raw partial bytes,
            # then post-settle reconnect replays persisted events and an empty snapshot.
            deps.engine.streams.frame(chat_id, "block_start", {"block_id": "live1", "kind": "text"})
            deps.engine.streams.frame(chat_id, "assistant_delta", {"block_id": "live1", "text": INTERRUPTED_RAW})
            with client.websocket_connect(f"/ws/chat/{chat_id}?after=0") as ws:
                frames = []
                while True:
                    msg = json.loads(ws.receive_text())
                    frames.append(msg)
                    if msg.get("type") == "stream_snapshot":
                        break
            snap = frames[-1]["payload"]
            replayed_types = [f["type"] for f in frames[:-1]]
            check("WS reconnect replays persisted legacy card + OpenUI rows and raw partial stream_snapshot",
                  "card" in replayed_types
                  and "card_action" in replayed_types
                  and replayed_types.count("assistant_message") == 2
                  and len(snap["blocks"]) == 1
                  and snap["blocks"][0]["text"] == INTERRUPTED_RAW,
                  f"types={replayed_types} snap_blocks={len(snap['blocks'])}")

            # Settle the live stream and reconnect: snapshot is cleared and final text is persisted.
            settled_text = MIXED_RAW + "\nSettled after reconnect."
            reopened.events_append(chat_id, "assistant_message", {"text": settled_text})
            deps.engine.streams.settled(chat_id, {"block_id": "live1"}, terminal=True)
            last_before = frames[-2]["seq"]
            with client.websocket_connect(f"/ws/chat/{chat_id}?after={last_before}") as ws:
                after_frames = []
                while True:
                    msg = json.loads(ws.receive_text())
                    after_frames.append(msg)
                    if msg.get("type") == "stream_snapshot":
                        break
            check("post-settle WS reconnect delivers settled raw row and empty stream_snapshot",
                  len(after_frames) == 2
                  and after_frames[0]["type"] == "assistant_message"
                  and after_frames[0]["payload"]["text"] == settled_text
                  and after_frames[1]["payload"]["blocks"] == [],
                  f"count={len(after_frames)}")

            # 4. Live preview truncation (>65536 chars) never truncates the persisted transcript.
            huge = ("x" * 66000) + "\n" + MIXED_RAW
            deps.engine.streams.frame(chat_id, "block_start", {"block_id": "big1", "kind": "text"})
            deps.engine.streams.frame(chat_id, "assistant_delta", {"block_id": "big1", "text": huge})
            big_snap = deps.engine.streams.snapshot(chat_id)
            reopened.events_append(chat_id, "assistant_message", {"text": huge})
            deps.engine.streams.settled(chat_id, {"block_id": "big1"}, terminal=True)
            saved_huge = reopened.events_after(chat_id, 0)[-1]["payload"]["text"]
            check("long live stream snapshot preserves full OpenUI text and matches persisted row",
                  big_snap["blocks"][0].get("truncated") is not True
                  and big_snap["blocks"][0]["text"] == huge
                  and saved_huge == huge,
                  f"snap_len={len(big_snap['blocks'][0]['text'])} saved_len={len(saved_huge)}")
            reopened._conn.close()
        finally:
            deps.engine.submit_user_message = orig_submit


def test_openui_node_persistence_suite() -> None:
    spike = ROOT / "docs" / "spikes" / "openui"
    package = json.loads((spike / "package.json").read_text(encoding="utf-8"))
    workflow = (ROOT / ".github" / "workflows" / "openui.yml").read_text(encoding="utf-8")
    wired = ("persistence.test.mjs" in package["scripts"]["test"]
             and "npm ci" in workflow and "npm test" in workflow)
    check("OpenUI Node persistence suite is wired into the OpenUI CI workflow", wired)
    if not (shutil.which("node") and (spike / "node_modules").is_dir()):
        print("OpenUI workflow installs npm deps and runs the suite in CI; "
              "local node_modules absent, skipping local node run")
        return
    env = dict(os.environ, OPENUI_TELEMETRY_DISABLED="1")
    proc = subprocess.run(
        ["node", str(spike / "persistence.test.mjs")],
        cwd=str(spike),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    check("OpenUI Node persistence, export, and reconnect suite passes",
          proc.returncode == 0 and "PASS" in proc.stdout,
          (proc.stdout + proc.stderr).strip())


def main() -> int:
    test_store_reconnect_and_legacy_isolation()
    test_openui_node_persistence_suite()
    fails = [name for name, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
