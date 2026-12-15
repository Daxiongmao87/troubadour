"""Live-to-stored ownership before a final response, including reconnect races."""
from journey_kit import Env
from playwright.sync_api import sync_playwright

from server.streams import ChatStreams

env = Env(seed=lambda store, uid, chat: store.claim_greeting(uid)).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(service_workers="block")
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        page.goto(env.base, wait_until="networkidle")
        page.evaluate("""() => {
          const chat_id = state.chatId;
          let seq = 100, revision = blocksFor(chat_id).revision;
          window.frame = (type, block_id, kind, text) => {
            handleEvent({type, chat_id, seq:null, payload:{revision:++revision, block_id, kind, ...(text === undefined ? {} : {text})}});
            renderStreamBlocks();
          };
          window.save = (type, block_id, text) => handleEvent({
            type, chat_id, seq:++seq, created_at:Date.now()/1000, payload:{block_id, text}
          });
          window.start = (id, text) => {
            frame('block_start', id, 'text');
            frame('assistant_delta', id, 'text', text);
            frame('block_end', id, 'text');
            frame('block_start', id+'-tool', 'tool');
          };
        }""")
        for i, terminal in enumerate(("error", "interrupted")):
            label = f"Segment {i}"
            page.evaluate("text => start('same', text)", label)
            assert page.get_by_text(label, exact=True).count() == 1
            if i:
                page.evaluate("exGroup.det.remove()")
            page.evaluate("text => save('assistant_progress','same',text)", label)
            assert page.get_by_text(label, exact=True).count() == 1
            assert not page.locator(".bubble--stream").count()
            assert not page.evaluate("blocksFor(state.chatId).blocks.has('same')")
            page.evaluate("term => save(term,null,'Try again')", terminal)
            assert page.evaluate("exGroup === null")
            print("PASS single live and stored row across", terminal, "and retry")
        page.evaluate("""() => {
          window.longText = 'word '.repeat(14000) + 'End';
          start('long', longText);
        }""")
        assert page.evaluate("document.querySelector('.bubble--stream .b__body').textContent.includes('End')")
        page.evaluate("save('assistant_progress','long',longText)")
        assert page.evaluate("document.querySelectorAll('.bubble--progress').length === 3")
        page.evaluate("""() => handleEvent({type:'stream_snapshot', chat_id:state.chatId,
          payload:{revision:blocksFor(state.chatId).revision, blocks:[{block_id:'long',kind:'text',text:longText}]}})""")
        page.evaluate("renderStreamBlocks()")
        assert not page.locator(".bubble--stream").count(), "late snapshot duplicated committed text"
        print("PASS long live prose and stale snapshot")
        browser.close()
finally:
    env.stop()

streams = ChatStreams()
streams.frame(1, "block_start", {"block_id": "long", "kind": "text"})
text = "word " * 14000 + "End"
streams.frame(1, "assistant_delta", {"block_id": "long", "text": text})
assert streams.snapshot(1)["blocks"][0]["text"] == text
streams.settled(1, {"block_id": "long"})
assert not streams.snapshot(1)["blocks"]
print("PASS full reconnect snapshot until persistence")
