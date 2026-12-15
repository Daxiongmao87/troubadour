"""J13-E30. Exercise the same live row sequence in Chromium and the APK."""

# No Clipboard permission needed. Observe the string the button passes to
# the clipboard adapter. The temporary transcript belongs to this page only.
PROBE = r"""(async () => {
  const sc = document.querySelector('.content');
  const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
  const beforeRows = document.querySelectorAll('.chat__inner > .bubble--agent, .chat__inner > .actgroup').length;
  let seq = state.events.reduce((n, row) => Math.max(n, row.seq), 0);
  function append(type, payload) {
    const event = {type, payload, seq: ++seq, chat_id: state.chatId, created_at: Date.now()/1000};
    state.events.push(event);
    appendEvent(event);
  }
  append('user_message', {text: 'Earlier messages\n\n'.repeat(90)});
  await frame();
  await frame();
  sc.scrollTop = 0;
  await frame();
  const start = sc.scrollTop;
  const away = !atBottom(sc);
  append('assistant_progress', {text:'**ProbeA1**', block_id:'first'});
  append('tool_call', {name:'chat.list', arguments:'{}', id:'a'});
  append('tool_result', {name:'chat.list', output:'ok', ok:true, id:'a'});
  await frame();
  const after = sc.scrollTop;
  const pill = !document.querySelector('.newmsg').hidden;
  const held = away && start === 0 && after === start && pill;
  if (!held) throw Error(JSON.stringify({start, after, away, pill, connected: sc.isConnected}));
  sc.scrollTop = sc.scrollHeight;
  append('assistant_progress', {text:'ProbeB2', block_id:'second'});
  append('tool_call', {name:'chat.list', arguments:'{}', id:'b'});
  append('tool_result', {name:'chat.list', output:'ok', ok:true, id:'b'});
  append('assistant_message', {text:'ProbeDone3.'});
  await frame();
  const rows = [...document.querySelectorAll('.chat__inner > .bubble--agent, .chat__inner > .actgroup')];
  const order = rows.slice(-5).map(n => n.matches('details') ? 'tools' :
    n.querySelector('.b__body').innerText).join('|');
  let copied;
  const original = window.copyBlock;
  try {
    window.copyBlock = text => { copied = text; };
    rows[rows.length-1].querySelector('.b__meta .copybtn').click();
  } finally { window.copyBlock = original; }
  return {held, pinned: atBottom(sc), ordered: rows.length >= beforeRows + 5 && order === 'ProbeA1|tools|ProbeB2|tools|ProbeDone3.',
          copy: copied === '**ProbeA1**\n\nProbeB2\n\nProbeDone3.'};
})()"""


def walk(signed_in, edge, shot):
    page = signed_in()
    try:
        assert page.wait_for("state.view === 'chat' && state.chatId && !!document.querySelector('.chat__inner') && !filling", 30)
        result = page.evaluate(PROBE)
        shot("E30_prose")
        edge("E30", len(result) == 4 and all(result.values()), str(result))
    finally:
        page.close()
