import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import {
  PROTOCOL_VERSION,
  describePersisted,
  exportJson,
  exportMarkdown,
  reconcileReconnect,
  replayPersisted,
} from "./persistence.mjs";

const REPO_ROOT = fileURLToPath(new URL("../../..", import.meta.url));

const MIXED_VALID = [
  "Intro prose before card.",
  "```openui",
  'root = Card([Text("Release status 🌒"), Row([Metric("Checks", "12"), Progress("Build", 85)]), Button("Inspect", "Show failing check")])',
  "```",
  "Middle prose between two cards.",
  "```openui",
  'root = Card([Text("Second card"), List(["Alpha", "Beta"])])',
  "```",
  "Closing prose.",
].join("\r\n");

const INTERRUPTED_UNCLOSED = 'Partial reply\n```openui\nroot = Card([Text("Cut off mid-stream';

// Drive real SQLite Store + ChatStreams + StreamRound + legacy card.emit from Python.
const pyScript = `
import json, secrets, sys, tempfile
from pathlib import Path
sys.path.insert(0, ${JSON.stringify(REPO_ROOT)})
from agentcore import cards
from agentcore.streaming import StreamRound
from server.db import Store
from server.streams import ChatStreams

mixed = ${JSON.stringify(MIXED_VALID)}
interrupted = ${JSON.stringify(INTERRUPTED_UNCLOSED)}

with tempfile.TemporaryDirectory() as tmp:
    db_path = str(Path(tmp) / "chat.db")
    store = Store(db_path)
    uid = store.create_user("persist179@example.invalid", secrets.token_urlsafe())
    chat_id = store.chat_create(uid, "OpenUI persistence")["id"]

    # 1. Legacy v1 card + settlement in the same chat
    legacy_spec = {
        "version": 1,
        "title": "Legacy summary",
        "components": [
            {"type": "stat", "label": "Status", "value": "OK"},
            {"type": "button", "label": "Approve", "style": "primary",
             "action": {"type": "send", "message": "Approved"}},
        ],
    }
    ok, err = cards.emit_card(uid, {"spec": legacy_spec}, store,
                              lambda t, p: store.events_append(chat_id, t, p))
    assert ok, err
    card_seq = [e for e in store.events_after(chat_id, 0) if e["type"] == "card"][0]["seq"]
    store.card_action_append_once(chat_id, card_seq, {"card_seq": card_seq, "label": "Approve", "values": {}})

    # 2. Streamed inline OpenUI message via real StreamRound + ChatStreams reconnect snapshot
    streams = ChatStreams()
    streams.frame(chat_id, "block_start", {"block_id": "b1", "kind": "text"})
    chunks = []
    def emit_chunk(kind, payload):
        if kind == "assistant_delta":
            chunks.append(payload["text"])
    sr = StreamRound(emit_chunk, lambda: None)
    for ch in mixed:
        sr(ch)
    sr.end()
    split_at = max(1, len(chunks) // 2)
    mid_frames = []
    for c in chunks[:split_at]:
        mid_frames.append({"type": "assistant_delta",
                           "payload": streams.frame(chat_id, "assistant_delta", {"block_id": "b1", "text": c})})
    mid_snapshot = streams.snapshot(chat_id)
    tail_frames = []
    for c in chunks[split_at:]:
        tail_frames.append({"type": "assistant_delta",
                            "payload": streams.frame(chat_id, "assistant_delta", {"block_id": "b1", "text": c})})
    store.events_append(chat_id, "assistant_message", {"text": sr.text("text")})
    streams.settled(chat_id, {"block_id": "b1"}, terminal=True)
    after_settle_snapshot = streams.snapshot(chat_id)

    # 3. Interrupted/unclosed inline OpenUI message persisted verbatim
    store.events_append(chat_id, "assistant_message", {"text": interrupted})
    store.events_append(chat_id, "interrupted", {"reason": "user_stop"})

    # 4. Live stream truncation (>65536 chars) reconciled by full persisted row
    long_prose = ("A" * 66000) + "\\n" + mixed
    streams.frame(chat_id, "block_start", {"block_id": "b_big", "kind": "text"})
    streams.frame(chat_id, "assistant_delta", {"block_id": "b_big", "text": long_prose})
    trunc_snapshot = streams.snapshot(chat_id)
    store.events_append(chat_id, "assistant_message", {"text": long_prose})
    streams.settled(chat_id, {"block_id": "b_big"}, terminal=True)
    store._conn.close()

    # Reopen SQLite from disk and return persisted events
    reopened = Store(db_path)
    try:
        events = reopened.events_after(chat_id, 0)
    finally:
        reopened._conn.close()

    print(json.dumps({
        "events": events,
        "mid_frames": mid_frames,
        "mid_snapshot": mid_snapshot,
        "tail_frames": tail_frames,
        "after_settle_snapshot": after_settle_snapshot,
        "trunc_snapshot": trunc_snapshot,
        "long_prose": long_prose,
    }))
`;

const fixture = JSON.parse(execFileSync("python3", ["-c", pyScript], { maxBuffer: 20 * 1024 * 1024 }));
const assistantEvents = fixture.events.filter(e => e.type === "assistant_message");
assert.equal(assistantEvents.length, 3);

// 1. Deterministic replay of persisted raw text and metadata (complete multi-block + CRLF + Unicode)
const savedMixed = assistantEvents[0].payload.text;
assert.equal(savedMixed, MIXED_VALID);
const described1 = describePersisted(savedMixed, { completed: true });
const described2 = replayPersisted({ raw: savedMixed, meta: described1.meta });
assert.equal(described2.metaMatch, true);
const reorderedMeta = {
  blocks: described1.meta.blocks,
  completed: described1.meta.completed,
  protocol: described1.meta.protocol,
};
assert.equal(replayPersisted({ raw: savedMixed, meta: reorderedMeta }).metaMatch, true);
assert.equal(replayPersisted({
  raw: savedMixed,
  meta: { ...described1.meta, completed: false },
}).metaMatch, false);
assert.equal(described2.meta.protocol, PROTOCOL_VERSION);
assert.equal(described2.finalTrees.filter(Boolean).length, 2);
assert.deepEqual(described2.finalTrees, described1.finalTrees);

// Interrupted/unclosed block never falsely promotes to a finalized card on reload
const savedInterrupted = assistantEvents[1].payload.text;
assert.equal(savedInterrupted, INTERRUPTED_UNCLOSED);
const intDesc = describePersisted(savedInterrupted, { completed: true });
const intReplay = replayPersisted({ raw: savedInterrupted, meta: intDesc.meta });
assert.equal(intReplay.metaMatch, true);
assert.equal(intReplay.finalTrees.filter(Boolean).length, 0);
assert.equal(intReplay.blocks.find(b => b.kind === "openui").state, "incomplete");

// 2. Legacy v1 card and card_action settlement coexist intact in persisted history
const legacyCard = fixture.events.find(e => e.type === "card");
const legacyAction = fixture.events.find(e => e.type === "card_action");
assert.equal(legacyCard.payload.spec.title, "Legacy summary");
assert.equal(legacyAction.payload.card_seq, legacyCard.seq);

// 3. Export functions preserve exact raw source with zero synthetic closures
const md = exportMarkdown(fixture.events);
assert.ok(md.includes(MIXED_VALID), "Markdown export must keep closed OpenUI source verbatim");
assert.ok(md.includes(INTERRUPTED_UNCLOSED), "Markdown export must keep interrupted source verbatim");
assert.ok(!md.includes('Cut off mid-stream")'), "Markdown export must not append synthetic closers");
assert.ok(md.includes("## Card: Legacy summary"), "Markdown export preserves legacy card fallback");
const unknownMd = exportMarkdown([
  { type: "assistant_progress", payload: { text: "Intermediate prose" } },
  { type: "tool_call", payload: { name: "shell", args: { cmd: "echo hi" } } },
]);
assert.ok(unknownMd.includes("## assistant_progress") && unknownMd.includes("Intermediate prose"),
  "Markdown export must not silently drop unknown event types");
assert.ok(unknownMd.includes("## tool_call") && unknownMd.includes('"cmd": "echo hi"'),
  "Markdown export includes structured text for unknown event payloads");

const exportedJson = JSON.parse(exportJson(fixture.events));
assert.equal(exportedJson.protocol, PROTOCOL_VERSION);
const exportedInterrupted = exportedJson.events.filter(e => e.type === "assistant_message")[1].payload.text;
assert.equal(exportedInterrupted, INTERRUPTED_UNCLOSED);
assert.equal(exportedJson.events.find(e => e.type === "card").payload.spec.title, "Legacy summary");

// 4. Reconnect reconciliation: mid-stream snapshot + duplicate frame ignored + settle
const mid = reconcileReconnect({
  persistedEvents: [legacyCard, legacyAction],
  snapshot: fixture.mid_snapshot,
  liveFrames: [...fixture.mid_frames, ...fixture.tail_frames],
});
assert.equal(mid.activePreviews.length, 1);
assert.equal(mid.activePreviews[0].actionsEnabled, false);
assert.ok(mid.activePreviews[0].trees.filter(Boolean).length >= 1,
  "reconnected stream restores provisional preview before settle");

const settled = reconcileReconnect({
  persistedEvents: [legacyCard, legacyAction],
  snapshot: fixture.mid_snapshot,
  liveFrames: fixture.tail_frames,
  settledEvent: assistantEvents[0],
});
assert.equal(settled.activePreviews.length, 0);
assert.equal(settled.settled.finalTrees.filter(Boolean).length, 2);
assert.equal(fixture.after_settle_snapshot.blocks.length, 0);

// 5. Full long live snapshot (no arbitrary truncation) reconciles with its persisted row;
// a flagged truncated snapshot must not finalize partial preview before settle.
const fullMid = reconcileReconnect({
  persistedEvents: [],
  snapshot: fixture.trunc_snapshot,
});
assert.equal(fixture.trunc_snapshot.blocks[0].text, fixture.long_prose);
assert.equal(fullMid.activePreviews[0].truncated, false);
assert.ok(fullMid.activePreviews[0].trees.filter(Boolean).length >= 2);
const flaggedMid = reconcileReconnect({
  persistedEvents: [],
  snapshot: { revision: 1, blocks: [{
    block_id: "cut", kind: "text", text: fixture.long_prose.slice(0, 65536), truncated: true,
  }] },
});
assert.equal(flaggedMid.activePreviews[0].truncated, true);
assert.deepEqual(flaggedMid.activePreviews[0].trees, []);
const truncSettled = reconcileReconnect({
  persistedEvents: [],
  snapshot: { revision: 1, blocks: [{
    block_id: "cut", kind: "text", text: fixture.long_prose.slice(0, 65536), truncated: true,
  }] },
  settledEvent: assistantEvents[2],
});
assert.equal(truncSettled.settled.raw, fixture.long_prose);
assert.equal(truncSettled.settled.finalTrees.filter(Boolean).length, 2);

console.log("PASS persistence, deterministic replay, raw-source export, legacy coexistence, and reconnect reconciliation");
