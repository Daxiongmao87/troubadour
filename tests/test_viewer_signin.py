"""J08-E01. Exercise the packaged viewer's form contract and delayed loads."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

SCRIPT = Path(__file__).resolve().parents[1] / "web" / "sandbox.js"
ORIGIN = "https://viewer.test"
FORM = """<div id="noVNC_credentials_dlg"><form>
<input id="noVNC_password_input" type="password">
<button id="noVNC_credentials_button" type="submit">Connect</button>
</form></div>
<div id="noVNC_status"></div><script>
const dialog = document.querySelector('div');
const banner = document.getElementById('noVNC_status');
banner.onclick = () => banner.classList.remove('noVNC_open');
document.querySelector('form').onsubmit = e => {
  e.preventDefault();
  const input = document.querySelector('input');
  dialog.dataset.result = input.value === 'sample' ? 'connected' : 'invalid';
  document.documentElement.classList.add('noVNC_connected');
  input.value = '';
  dialog.classList.remove('noVNC_open');
};
</script>"""


def run(browser, width):
    page = browser.new_page(viewport=dict(width=width, height=812))
    page.route("**/*", lambda route: route.fulfill(
        content_type="text/html",
        body=FORM if route.request.url != ORIGIN + "/" else '<iframe class="pane__frame"></iframe><div class="pane__hint"></div>'))
    # loadDesktopSessionFrame probes availability server-side first.
    # Registered after the catch-all so it wins; the viewer fetch below
    # still falls through to the FORM fixture.
    page.route("**/api/desktop/available*", lambda route: route.fulfill(
        content_type="application/json", body='{"available": true}'))
    page.goto(ORIGIN)
    page.evaluate("""() => {
      window.$ = s => document.querySelector(s);
      window.state = {sandboxStatus:'running', desktopSession:'primary'};
      window.requests = [];
      window.api = async path => {
        requests.push(path);
        if (window.delay) await new Promise(resolve => window.release = resolve);
        if (window.fail) throw Error('unavailable');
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
      finishProbe({ok:true, json: async () => ({available:true})});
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
    pane = page.locator('iframe')
    expect(pane).to_be_hidden()
    assert page.evaluate('requests') == []
    frame.locator('#noVNC_status').evaluate("el => el.className='noVNC_open noVNC_status_warn'")
    dialog.evaluate("el => el.classList.add('noVNC_open')")
    expect(dialog).to_have_attribute('data-result', 'connected')
    expect(pane).to_be_visible()
    expect(frame.locator('#noVNC_status.noVNC_open')).to_have_count(0)
    assert page.evaluate('requests') == ['/api/desktop/password']
    print('PASS', width, 'waited for viewer credentials request')
    page.evaluate("""() => {
      window.navigations = 0;
      new MutationObserver(records => navigations += records.length)
        .observe($('iframe'), {attributeFilter:['src']});
      finishProbe({ok:true, json: async () => ({available:true})});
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
    expect(pane).to_be_hidden()
    page.evaluate("document.querySelector('iframe').src='/unrelated'")
    page.wait_for_function("document.querySelector('iframe').contentDocument?.location.pathname === '/unrelated'")
    dialog.evaluate("el => el.classList.add('noVNC_open')")
    page.evaluate('release()')
    expect(frame.locator('input')).to_have_value('')
    assert dialog.get_attribute('data-result') is None
    assert len(page.evaluate('requests')) == 2
    print('PASS', width, 'late project response discarded after navigation')
    page.evaluate("delay=false; window.fail=true; loadDesktopSessionFrame(true)")
    page.wait_for_function("$('iframe').contentDocument?.location.pathname === '/desktop/sessions/project-2/vnc.html'")
    dialog.evaluate("el => el.classList.add('noVNC_open')")
    retry = page.get_by_role('button', name='Retry')
    expect(retry).to_be_visible()
    expect(pane).to_be_hidden()
    page.evaluate("fail=false; loadDesktopSessionFrame(false); window.failedDoc=$('iframe').contentDocument")
    retry.click()
    expect(retry).to_have_count(0)
    page.wait_for_function("$('iframe').contentDocument !== window.failedDoc")
    dialog.evaluate("el => el.classList.add('noVNC_open')")
    expect(dialog).to_have_attribute('data-result', 'connected')
    expect(pane).to_be_visible()
    expect(frame.locator('input')).to_have_value('')
    print('PASS', width, 'project sign-in failure concealed and Retry connected')
    frame.locator('html').evaluate("""el => {
        el.classList.remove('noVNC_connected');
        el.querySelector('#noVNC_status').className='noVNC_open noVNC_status_error';
    }""")
    expect(retry).to_be_visible()
    expect(pane).to_be_hidden()
    print('PASS', width, 'viewer rejection offers Retry')
    page.close()


if __name__ == '__main__':
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (375, 1280):
            run(browser, width)
        browser.close()
