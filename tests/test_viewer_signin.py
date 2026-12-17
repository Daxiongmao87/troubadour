"""J08-E01. Exercise the packaged viewer's form contract and delayed loads."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

SCRIPT = Path(__file__).resolve().parents[1] / "web" / "sandbox.js"
ORIGIN = "https://viewer.test"
FORM = """<div id="noVNC_credentials_dlg"><form>
<input id="noVNC_password_input" type="password">
<button id="noVNC_credentials_button" type="submit">Connect</button>
</form></div>
<script>
const dialog = document.querySelector('div');
document.querySelector('form').onsubmit = e => {
  e.preventDefault();
  const input = document.querySelector('input');
  dialog.dataset.result = input.value === 'sample' ? 'connected' : 'invalid';
  input.value = '';
  dialog.classList.remove('noVNC_open');
};
</script>"""


def run(browser, width):
    page = browser.new_page(viewport=dict(width=width, height=812))
    page.route("**/*", lambda route: route.fulfill(
        content_type="text/html",
        body=FORM if route.request.url != ORIGIN + "/" else '<iframe class="pane__frame"></iframe>'))
    page.goto(ORIGIN)
    page.evaluate("""() => {
      window.$ = s => document.querySelector(s);
      window.state = {sandboxStatus:'running', desktopSession:'primary'};
      window.requests = [];
      window.api = async path => {
        requests.push(path);
        if (window.delay) await new Promise(resolve => window.release = resolve);
        return {password:'sample'};
      };
    }""")
    # Load only the viewer code. The rest of sandbox.js boots the app.
    source = SCRIPT.read_text()
    page.add_script_tag(content=source[source.index('function paintTakeover'):source.index('async function refreshSandbox(')])
    # Hold successful probes across a stop and a competing pane refresh.
    page.evaluate("""() => {
      window.holdProbe = () => {
        const fetch = window.fetch;
        window.fetch = () => new Promise(resolve => window.finishProbe = resolve);
        loadDesktopSessionFrame(false);
        window.fetch = fetch;
      };
      holdProbe();
      state.sandboxStatus = 'stopped';
      finishProbe({ok:true});
    }""")
    assert page.evaluate("!$('iframe').dataset.sessionSrc && !$('iframe').hasAttribute('src')")
    print('PASS', width, 'stopped viewer ignored late probe')
    page.evaluate("""() => {
      state.sandboxStatus = 'running';
      holdProbe();
      loadDesktopSessionFrame(false);
    }""")
    frame = page.frame_locator('iframe')
    dialog = frame.locator('#noVNC_credentials_dlg')
    expect(dialog).to_be_attached()
    assert page.evaluate('requests') == []
    dialog.evaluate("el => el.classList.add('noVNC_open')")
    expect(dialog).to_have_attribute('data-result', 'connected')
    assert page.evaluate('requests') == ['/api/desktop/password']
    print('PASS', width, 'waited for viewer credentials request')
    page.evaluate("""() => {
      window.navigations = 0;
      new MutationObserver(records => navigations += records.length)
        .observe($('iframe'), {attributeFilter:['src']});
      finishProbe({ok:true});
    }""")
    assert page.evaluate('navigations') == 0
    expect(dialog).to_have_attribute('data-result', 'connected')
    page.evaluate('loadDesktopSessionFrame(true)')
    page.wait_for_function('navigations === 1')
    expect(dialog).not_to_have_attribute('data-result', 'connected')
    print('PASS', width, 'overlap preserved viewer and explicit reload replaced it')
    page.evaluate("""() => {
      window.delay = true;
      state.desktopSession='project-2';
      state.desktopSessions=[{session_id:'project-2',viewer_url:'/desktop/sessions/project-2/vnc.html',
        ws_path:'desktop/sessions/project-2/websockify'}];
      loadDesktopSessionFrame(true);
    }""")
    page.wait_for_function("document.querySelector('iframe').contentDocument?.location.pathname === '/desktop/sessions/project-2/vnc.html'")
    dialog.evaluate("el => el.classList.add('noVNC_open')")
    page.wait_for_function("typeof window.release === 'function'")
    page.evaluate("document.querySelector('iframe').src='/unrelated'")
    page.wait_for_function("document.querySelector('iframe').contentDocument?.location.pathname === '/unrelated'")
    dialog.evaluate("el => el.classList.add('noVNC_open')")
    page.evaluate('release()')
    expect(frame.locator('input')).to_have_value('')
    assert dialog.get_attribute('data-result') is None
    assert len(page.evaluate('requests')) == 2
    print('PASS', width, 'late project response discarded after navigation')
    page.close()


if __name__ == '__main__':
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (375, 1280):
            run(browser, width)
        browser.close()
