/* Live chat blocks and snapshots. Stored events remain the transcript. */
const liveBlocks = new Map();
let streamPaintQueued = false;
let streamClock = null;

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
    for (const [oldId, block] of current.blocks) {
      block.node?.remove();
      if (typeof detachStreamMachinery === 'function') detachStreamMachinery(oldId);
    }
    // A delayed reconnect snapshot must not resurrect prose owned by history.
    const committed = new Set(state.events
      .filter(row => row.chat_id === event.chat_id && row.type === 'assistant_progress')
      .map(row => row.payload.block_id));
    current.blocks = new Map((p.blocks || [])
      .filter(block => !committed.has(block.block_id))
      .map(block => [block.block_id, block]));
    current.revision = p.revision;
  } else {
    if (p.revision <= current.revision) return;
    current.revision = p.revision;
    const block = current.blocks.get(p.block_id);
    if (event.type === 'block_start') {
      current.blocks.set(p.block_id, { ...p, text: '' });
      syncLiveHeaderStatus(event);
      if (p.kind !== 'thinking' || state.showReason !== 'off') clearWorkingIndicator();
    } else if (block && event.type === 'block_end') {
      if (p.discard) forgetStreamBlock(current, p.block_id, { prune: true });
      else Object.assign(block, p, { ended: true });
    } else if (block) {
      block.text += p.text || '';
    }
  }
  queueStreamPaint();
}

function forgetStreamBlock(current, id, opts = {}) {
  current.blocks.get(id)?.node?.remove();
  current.blocks.delete(id);
  if (typeof detachStreamMachinery === 'function') detachStreamMachinery(id, opts);
}

/** Replace the provisional content only when its matching stored row lands. */
function reconcileStream(event) {
  const current = liveBlocks.get(event.chat_id);
  if (!current) return;
  if (['assistant_message', 'error', 'interrupted'].includes(event.type)) {
    for (const [id, block] of current.blocks) {
      block.node?.remove();
      if (typeof detachStreamMachinery === 'function') detachStreamMachinery(id);
    }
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
    if (typeof updateStreamMachinery === 'function') updateStreamMachinery(block);
  } else if (block.drawnText !== block.text || block.drawnEnd !== block.ended) {
    const body = block.node.lastElementChild;
    if (block.kind === 'text') {
      body.replaceChildren(renderMarkdown(blockText(block)));
    } else {
      body.textContent = blockText(block);
      if (typeof updateStreamMachinery === 'function') updateStreamMachinery(block);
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
      if (typeof detachStreamMachinery === 'function') detachStreamMachinery(block.block_id, { prune: true });
      continue;
    }
    clearWorkingIndicator();
    if (!block.node || !block.node.isConnected) {
      block.node = BLOCK_RENDERERS[block.kind]?.(block);
      if (!block.node) continue;
      block.node.dataset.blockId = block.block_id;
      if (block.kind === 'thinking' || block.kind === 'tool') {
        const text = block.kind === 'tool' && blocks.find(b => b.kind === 'text' && b.node?.isConnected);
        if (text && exGroup?.det.dataset.prose !== text.block_id) {
          exSettle();
          exReset();
        }
        attachStreamMachinery(block, block.node, inner);
        if (text) {
          exGroup.det.dataset.prose = text.block_id;
          text.node.after(exGroup.det);
        }
      } else {
        insertAboveQueued(inner, block.node);
      }
      block.drawnText = null;
    }
    paintBlock(block);
    if (!thinking) thinking = block.kind === 'thinking' && !block.ended;
  }
  if (thinking && streamClock === null) {
    streamClock = setTimeout(() => {
      streamClock = null;
      queueStreamPaint();
    }, 250);
  }
  pinOrPill(scroller, pinned);
}


// Each committed prose segment ends the preceding machinery group. Only
// the terminal message carries the turn's timestamp and copy action.
function progressRow(ev) {
  const node = el('div', 'bubble bubble--agent bubble--progress');
  const body = el('div', 'b__body');
  body.appendChild(renderMarkdown(stripNotify(ev.payload.text)));
  node.appendChild(body);
  return node;
}

function turnSource(event) {
  const parts = [event.payload.text || ''];
  const rows = state.events.filter(e => e.chat_id === event.chat_id && e.seq < event.seq)
    .sort((a, b) => b.seq - a.seq);
  for (const row of rows) {
    if (['user_message', 'assistant_message', 'error', 'interrupted'].includes(row.type)) break;
    if (row.type === 'assistant_progress') parts.unshift(stripNotify(row.payload.text));
  }
  return parts.join('\n\n');
}

// Keep a pending drawer in place if its prose was already on screen.
// Otherwise this is a fresh boundary, including when rebuilding history.
function commitProgress(ev) {
  if (exGroup?.det.isConnected && exGroup.det.dataset.prose === ev.payload.block_id) {
    const node = progressRow(ev);
    node.dataset.eventSeq = ev.seq;
    exGroup.det.before(node);
    return true;
  }
  exSettle();
  exReset();
  return false;
}

function actText(ev) {
  const p = ev.payload || {};
  if (ev.type === 'tool_call') {
    return JSON.stringify(p.args === undefined ? null : p.args, null, 2);
  }
  if (ev.type === 'tool_result') return String(p.output || '');
  if (ev.type === 'attachment') {
    return (p.attachments || []).map((a) => a.name).join(', ');
  }
  return String(p.text || '');
}

function actLiveStats(g) {
  let liveWords = 0;
  let liveMs = 0;
  let hasLive = false;
  if (g.liveBlocks && g.liveBlocks.size) {
    for (const blk of g.liveBlocks.values()) {
      if (!blk.ended) hasLive = true;
      if (blk.kind === 'thinking') {
        liveWords += blk.words || 0;
        liveMs += blk.ms || 0;
      }
    }
  }
  const totalWords = g.thinkWords + liveWords;
  let elapsedMs = g.frozenMs != null ? g.frozenMs : Math.max(g.ms + liveMs, g.spanMs || 0);
  if (g.status === 'running' && g.startedAtMs) {
    elapsedMs = Math.max(elapsedMs, Date.now() - g.startedAtMs);
  }
  return { totalWords, elapsedMs, hasLive };
}

function fmtActWords(n) {
  const w = Math.max(0, Math.round(Number(n) || 0));
  if (w >= 1000) return (w / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
  return `${w}w`;
}

function fmtActElapsed(ms) {
  const s = Math.max(0, Math.floor((Number(ms) || 0) / 1000));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const r = s % 60;
  return r ? `${m}m${r}s` : `${m}m`;
}

function actSyncStep(g) {
  if (!g || !g.mStep) return '';
  const text = g.status === 'running' ? String(g.activeStep || '').trim() : '';
  if (text) {
    g.mStep.textContent = text;
    g.mStep.title = text;
    g.mStep.hidden = false;
    return text;
  }
  g.activeStep = '';
  g.mStep.textContent = '';
  g.mStep.removeAttribute('title');
  g.mStep.hidden = true;
  return '';
}

function clearWorkingIndicator() {
  document.querySelectorAll('.turn-working').forEach((n) => n.remove());
}

function clearStoppingToast() {
  document.querySelectorAll('#toasts .toast').forEach((t) => {
    if (t.textContent === 'stopping the turn') t.remove();
  });
}

const ACTIVE_STATUS_RE = /^(working|thinking|writing|running\s)/i;

function syncWorkingIndicator() {
  const busy = !!(state.chatId && state.busy[state.chatId]);
  const stEl = $('.avatar__status');
  const curStatus = stEl ? (stEl.textContent || '').trim() : '';
  if (!busy) {
    clearWorkingIndicator();
    if (ACTIVE_STATUS_RE.test(curStatus)) setStatus('ready', 'ready');
    return;
  }
  if (curStatus.toLowerCase() === 'ready') setStatus('status', 'working…');
  if (state.view !== 'chat' || filling) return;
  const inner = $('.chat__inner');
  if (!inner) return;
  const live = liveBlocks.get(state.chatId);
  const hasVisibleOutput = !!(state.streamNode || state.streamThink
    || (live && live.blocks.size)
    || (exGroup && exGroup.det.isConnected && exGroup.status === 'running'));
  if (hasVisibleOutput) {
    clearWorkingIndicator();
    return;
  }
  if (inner.querySelector('.turn-working')) return;
  const sc = $('.content');
  const wasBottom = atBottom(sc);
  const row = el('div', 'turn-working');
  row.setAttribute('role', 'status');
  row.setAttribute('aria-live', 'polite');
  const spin = el('span', 'turn-working__spin');
  spin.setAttribute('aria-hidden', 'true');
  spin.appendChild(icon('loader', { size: 13 }));
  row.append(spin, el('span', 'turn-working__text', 'Working…'));
  insertAboveQueued(inner, row);
  pinOrPill(sc, wasBottom);
}

function syncLiveHeaderStatus(ev) {
  if (!ev || ev.chat_id !== state.chatId) return;
  const p = ev.payload || {};
  if (ev.type === 'user_message') {
    clearStoppingToast();
    setStatus('status', 'working…');
    syncWorkingIndicator();
  } else if (ev.type === 'tool_call') {
    clearWorkingIndicator();
    setStatus('status', `running ${p.name || 'tool'}…`);
  } else if (ev.type === 'tool_result') {
    setStatus('status', 'working…');
  } else if (ev.type === 'block_start') {
    if (p.kind === 'tool') setStatus('status', `running ${p.name || 'tool'}…`);
    else if (p.kind === 'thinking') setStatus('status', 'thinking…');
    else if (p.kind === 'text') setStatus('status', 'writing…');
  } else if (ev.type === 'status') {
    setStatus('status', p.text || 'working…');
  } else if (ev.type === 'error') {
    clearWorkingIndicator();
    setStatus('error', p.text || '');
  } else if (ev.type === 'assistant_message' || ev.type === 'interrupted') {
    clearWorkingIndicator();
    clearStoppingToast();
    setStatus('ready', 'ready');
  }
}
