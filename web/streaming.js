/* Live chat blocks and snapshots. Stored events remain the transcript. */
const liveBlocks = new Map();
let streamPaintQueued = false;
let streamClock = null;
const MAX_STREAM_TEXT = 65536;

function blocksFor(chatId) {
  if (!liveBlocks.has(chatId)) liveBlocks.set(chatId, { revision: 0, blocks: new Map() });
  return liveBlocks.get(chatId);
}

/** Apply one revision, accepting a full snapshot after a reconnect. */
function streamFrame(event) {
  if (event.chat_id !== state.chatId) return;
  const p = event.payload || {};
  if (!p.block_id && event.type === 'assistant_delta') {
    streamAppend(event);
    return;
  }
  const current = blocksFor(event.chat_id);
  if (event.type === 'stream_snapshot') {
    current.blocks.forEach(block => block.node?.remove());
    current.blocks = new Map((p.blocks || []).map(block => [block.block_id, block]));
    current.revision = p.revision;
  } else {
    if (p.revision <= current.revision) return;
    current.revision = p.revision;
    const block = current.blocks.get(p.block_id);
    if (event.type === 'block_start') {
      current.blocks.set(p.block_id, { ...p, text: '' });
    } else if (block && event.type === 'block_end') {
      if (p.discard) forgetStreamBlock(current, p.block_id);
      else Object.assign(block, p, { ended: true });
    } else if (block) {
      const expanded = block.text + (p.text || '');
      block.text = expanded.slice(0, MAX_STREAM_TEXT);
      block.truncated ||= expanded.length > MAX_STREAM_TEXT;
    }
  }
  queueStreamPaint();
}

function forgetStreamBlock(current, id) {
  current.blocks.get(id)?.node?.remove();
  current.blocks.delete(id);
}

/** Replace the provisional content only when its matching stored row lands. */
function reconcileStream(event) {
  const current = liveBlocks.get(event.chat_id);
  if (!current) return;
  if (['assistant_message', 'error', 'interrupted'].includes(event.type)) {
    current.blocks.forEach(block => block.node?.remove());
    current.blocks.clear();
  } else if (event.payload?.block_id) {
    forgetStreamBlock(current, event.payload.block_id);
  }
}

function queueStreamPaint() {
  if (streamPaintQueued) return;
  streamPaintQueued = true;
  requestAnimationFrame(() => {
    streamPaintQueued = false;
    renderStreamBlocks();
  });
}

const BLOCK_RENDERERS = {
  thinking(block) {
    const row = thinkingRow({
      text: block.text || '',
      words: 0,
    }, true);
    if (!row) return null;
    row.classList.add('think--stream');
    return row;
  },
  text() {
    const row = el('div', 'bubble bubble--agent bubble--stream');
    row.appendChild(el('div', 'b__body'));
    return row;
  },
  tool(block) {
    const row = el('details', 'tool tool--stream');
    row.append(el('summary', 'tool__head', `Preparing ${block.name || 'tool'}…`),
      el('pre', 'tool__body'));
    return row;
  },
};

function blockText(block) {
  return block.text + (block.truncated ? '\n[Live preview truncated]' : '');
}

function paintBlock(block) {
  if (block.kind === 'thinking') {
    const count = block.text.trim() ? block.text.trim().split(/\s+/).length : 0;
    const elapsed = block.ended ? (block.ms || 0) : Date.now() - block.started_at * 1000;
    block.node.querySelector('summary span').textContent = block.ended
      ? `Thought for ${Math.max(1, Math.round(elapsed / 1000))}s · ${block.words ?? count} words`
      : `Thinking · ${Math.max(0, Math.floor(elapsed / 1000))}s · ${count} words`;
    block.node.querySelector('.think__body').textContent = blockText(block);
  } else if (block.drawnText !== block.text || block.drawnEnd !== block.ended) {
    const body = block.node.lastElementChild;
    if (block.kind === 'text') {
      body.replaceChildren(renderMarkdown(blockText(block)));
    } else {
      body.textContent = blockText(block);
    }
    block.drawnText = block.text;
    block.drawnEnd = block.ended;
  }
}

/** Restore the live blocks after the saved transcript finishes rendering. */
function renderStreamBlocks() {
  if (filling || state.view !== 'chat') return;
  const inner = $('.chat__inner');
  const current = liveBlocks.get(state.chatId);
  if (!inner || !current) return;
  const scroller = $('.content');
  const pinned = atBottom(scroller);
  let thinking = false;
  const blocks = [...current.blocks.values()].sort((a, b) =>
    Number(b.kind === 'thinking') - Number(a.kind === 'thinking'));
  for (const block of blocks) {
    if (block.kind === 'thinking' && state.showReason === 'off') {
      block.node?.remove();
      continue;
    }
    if (!block.node || !block.node.isConnected) {
      block.node = BLOCK_RENDERERS[block.kind]?.(block);
      if (!block.node) continue;
      block.node.dataset.blockId = block.block_id;
      const following = block.kind === 'thinking'
        ? inner.querySelector('.bubble--stream, .tool--stream') : null;
      if (following) inner.insertBefore(block.node, following);
      else insertAboveQueued(inner, block.node);
      block.drawnText = null;
    }
    paintBlock(block);
    thinking ||= block.kind === 'thinking' && !block.ended;
  }
  if (thinking && streamClock === null) {
    streamClock = setTimeout(() => {
      streamClock = null;
      queueStreamPaint();
    }, 250);
  }
  pinOrPill(scroller, pinned);
}
