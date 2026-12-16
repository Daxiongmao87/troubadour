// Persistence metadata, deterministic history replay, raw-source export,
// and reconnect reconciliation for inline OpenUI messages (#179).
// Only original model bytes belong in storage and exports; synthetic
// closures are strictly transient preview state.
import { project } from "./framing.mjs";
import { validate } from "./registry.mjs";

export const PROTOCOL_VERSION = "openui-inline/1";

function stableStringify(value) {
  if (Array.isArray(value)) return `[${value.map(stableStringify).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort()
      .map(k => `${JSON.stringify(k)}:${stableStringify(value[k])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

function collectIds(node, out = []) {
  if (!node || typeof node !== "object") return out;
  if (node.componentId) out.push(node.componentId);
  if (Array.isArray(node.props?.children)) {
    for (const child of node.props.children) collectIds(child, out);
  }
  return out;
}

/**
 * Derive deterministic versioned UI metadata from persisted raw assistant text.
 * Never mutates `raw` or appends synthetic closures.
 */
export function describePersisted(raw, { completed = true } = {}) {
  const blocks = project(raw, true);
  if (blocks.map(b => b.raw).join("") !== raw) {
    throw new Error("projection did not preserve raw source bytes");
  }
  const blockMeta = [];
  const finalTrees = [];
  for (const block of blocks) {
    if (block.kind !== "openui") {
      blockMeta.push({ kind: block.kind });
      finalTrees.push(null);
      continue;
    }
    if (block.suffix !== null) {
      throw new Error("terminal projection must not carry a synthetic suffix");
    }
    const finalValid = completed && block.state === "closed";
    const tree = finalValid ? validate(block.source, false) : null;
    const ids = tree ? collectIds(tree) : [];
    blockMeta.push({
      kind: "openui",
      state: block.state,
      valid: Boolean(tree),
      componentCount: ids.length,
      componentIds: ids,
    });
    finalTrees.push(tree);
  }
  return {
    raw,
    meta: {
      protocol: PROTOCOL_VERSION,
      completed: Boolean(completed),
      blocks: blockMeta,
    },
    blocks,
    finalTrees,
  };
}

/**
 * Replay a persisted record deterministically after reload or history fetch.
 * Verifies the stored metadata matches fresh projection of the raw source.
 */
export function replayPersisted(record) {
  const completed = record.meta?.completed ?? true;
  const fresh = describePersisted(record.raw, { completed });
  const metaMatch = record.meta
    ? stableStringify(fresh.meta) === stableStringify(record.meta)
    : true;
  return { ...fresh, metaMatch };
}

/**
 * Export persisted chat events as Markdown while preserving every assistant
 * message's exact raw source (zero synthetic closures on closed or interrupted blocks).
 */
export function exportMarkdown(events) {
  const parts = [];
  for (const ev of events) {
    const p = ev.payload || {};
    if (ev.type === "user_message") {
      parts.push(`## User\n\n${p.text ?? ""}`);
    } else if (ev.type === "assistant_message") {
      parts.push(`## Assistant\n\n${p.text ?? ""}`);
    } else if (ev.type === "card") {
      const title = p.spec?.title || "Card";
      const count = Array.isArray(p.spec?.components) ? p.spec.components.length : 0;
      parts.push(`## Card: ${title}\n\n_Legacy v1 card (${count} components)_`);
    } else if (ev.type === "card_action") {
      parts.push(`_Card action settled: ${p.label || "submitted"}_`);
    } else if (ev.type === "interrupted") {
      parts.push(`_Turn interrupted_`);
    } else {
      const body = typeof p.text === "string" ? p.text : JSON.stringify(p, null, 2);
      parts.push(`## ${ev.type}\n\n${body}`);
    }
  }
  return parts.join("\n\n");
}

/**
 * Export persisted chat events as structured JSON preserving raw text and
 * legacy card specs verbatim, with zero synthetic closures.
 */
export function exportJson(events) {
  return JSON.stringify({
    protocol: PROTOCOL_VERSION,
    events: events.map(ev => ({
      seq: ev.seq,
      type: ev.type,
      payload: ev.payload,
    })),
  }, null, 2);
}

/**
 * Model WebSocket reconnect reconciliation against server/streams.py snapshots
 * and persisted assistant_message / interrupted events (web/streaming.js).
 */
export function reconcileReconnect({ persistedEvents = [], snapshot = null, liveFrames = [], settledEvent = null }) {
  const replayed = persistedEvents
    .filter(e => e.type === "assistant_message")
    .map(e => describePersisted(e.payload?.text ?? "", { completed: true }));

  let revision = 0;
  const liveBlocks = new Map();
  if (snapshot) {
    revision = snapshot.revision || 0;
    for (const block of snapshot.blocks || []) {
      liveBlocks.set(block.block_id, { ...block });
    }
  }
  for (const frame of liveFrames) {
    const p = frame.payload || {};
    if ((p.revision || 0) <= revision) continue;
    revision = p.revision;
    if (frame.type === "block_start") {
      liveBlocks.set(p.block_id, { ...p, text: "" });
    } else if (frame.type === "block_end") {
      const cur = liveBlocks.get(p.block_id);
      if (cur) {
        if (p.discard) liveBlocks.delete(p.block_id);
        else Object.assign(cur, p, { ended: true });
      }
    } else if (frame.type === "assistant_delta" || frame.type === "block_delta") {
      const cur = liveBlocks.get(p.block_id);
      if (cur) cur.text = (cur.text || "") + (p.text || "");
    }
  }

  let settled = null;
  if (settledEvent && ["assistant_message", "interrupted", "error"].includes(settledEvent.type)) {
    liveBlocks.clear();
    if (settledEvent.type === "assistant_message") {
      settled = describePersisted(settledEvent.payload?.text ?? "", { completed: true });
    } else {
      settled = {
        raw: settledEvent.payload?.text ?? "",
        interrupted: true,
        finalTrees: [],
      };
    }
  }

  // Build provisional preview state for any still-active text block.
  const activePreviews = [];
  for (const block of liveBlocks.values()) {
    if (block.kind !== "text") continue;
    if (block.truncated) {
      activePreviews.push({
        block_id: block.block_id,
        truncated: true,
        actionsEnabled: false,
        trees: [],
      });
      continue;
    }
    const projected = project(block.text || "", false);
    const trees = projected
      .filter(b => b.kind === "openui")
      .map(b => {
        const src = b.state === "closed"
          ? b.source
          : b.state === "preview" && b.suffix !== null
            ? b.source + b.suffix
            : "";
        return src ? validate(src, true) : null;
      });
    activePreviews.push({
      block_id: block.block_id,
      truncated: false,
      actionsEnabled: false,
      projected,
      trees,
    });
  }

  return { replayed, revision, activePreviews, settled };
}
