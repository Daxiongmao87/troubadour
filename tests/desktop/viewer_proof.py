"""Capture the real viewer before and after a change without a host VNC port."""
import os
from pathlib import Path
import secrets
import subprocess
import sys

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
from journey_kit import Env

# Only the test app's upstream address changes. Both transports must target
# the same disposable container. Never fall back to a desktop on the host.
SERVER = """
from server import desktop
import os, runpy
address = os.environ['VIEWER_FIXTURE']
desktop._base = lambda uid: 'http://' + address
desktop._session_ws_url = lambda uid, sid: 'ws://' + address + '/websockify'
runpy.run_module('server.main', run_name='__main__')
"""
START = """
Xvfb :1 -screen 0 1600x900x24 -nolisten tcp -retro >/tmp/x.log 2>&1 &
while ! xdpyinfo -display :1 >/dev/null 2>&1; do kill -0 "$!"; sleep .1; done
x11vnc -rfbport 5900 -localhost -display :1 -forever -shared -passwdfile /tmp/vnc.pass >/tmp/vnc.log 2>&1 &
while ! grep -q '^PORT=5900' /tmp/vnc.log; do kill -0 "$!"; sleep .1; done
exec websockify 6080 localhost:5900 --web /usr/share/novnc
"""


class ViewerEnv(Env):
    def _spawn_server(self):
        with (self.tmp / 'server.log').open('a') as log:
            return subprocess.Popen([sys.executable, '-c', SERVER], cwd=ROOT,
                                    env=dict(self._srv_env, VIEWER_FIXTURE=self.address),
                                    stdout=log, stderr=log)


def capture(browser, env, baseline, phase, width, theme):
    page = browser.new_page(viewport={'width': width, 'height': 812}, service_workers='block')
    try:
        page.context.add_cookies([dict(name='tb_session', value=env.cookie, url=env.base)])
        page.add_init_script(f"localStorage.setItem('tb-theme','{theme}')")
        if phase == 'before':
            page.route('**/sandbox.js*', lambda r: r.fulfill(body=baseline, content_type='application/javascript'))
        def trace(response):
            if response.url.endswith(('/api/desktop/password', '/desktop/vnc.html', '/sandbox.js')):
                print(phase, width, theme, response.url.split('/')[-1], response.status, flush=True)
        page.on('response', trace)
        page.on('websocket', lambda ws: print(phase, 'socket opened', flush=True))
        page.goto(env.base)
        page.locator('.header__toggle').click()
        frame = page.frame_locator('.pane__frame')
        if phase == 'before' and 'function signInDesktopViewer(' not in baseline:
            frame.locator('#noVNC_credentials_dlg.noVNC_open').wait_for()
        else:
            try:
                frame.locator('html.noVNC_connected').wait_for()
            except Exception:
                print('Viewer state', frame.locator('html').get_attribute('class'),
                      'prompt visible', frame.locator('#noVNC_credentials_dlg.noVNC_open').is_visible())
                raise
            expect(frame.locator('#noVNC_status.noVNC_open')).to_be_hidden()
        expect(frame.locator('#noVNC_password_input')).to_have_value('')
        page.screenshot(animations='disabled', path=f'shots/viewer/{phase}-{width}-{theme}.png')
        print('PASS', phase, width, theme)
    finally:
        page.close()


def compare(baseline, image):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for phase in ('before', 'after'):
            env = ViewerEnv(seed=lambda store, uid, chat: store.claim_greeting(uid))
            home = env.tmp / 'sand' / str(env.uid)
            scratch = home / 'display'
            scratch.mkdir(parents=True)
            secret = secrets.token_hex(16)
            for directory in (home, scratch):
                with (directory / 'vnc.pass').open('x') as fh:
                    os.fchmod(fh.fileno(), 0o600)
                    fh.write(secret)
            container = subprocess.check_output([
                'docker', 'run', '--read-only', '-d', '--user', f'{os.getuid()}:{os.getgid()}',
                '-v', f'{scratch}:/tmp', '-e', 'HOME=/tmp', '--entrypoint', 'sh', image, '-ec', START,
            ], text=True).strip()
            try:
                host = subprocess.check_output(['docker', 'inspect', '-f',
                                                '{{.NetworkSettings.IPAddress}}', container], text=True).strip()
                if not host:
                    raise RuntimeError('No disposable viewer address')
                env.address = host + ':6080'
                subprocess.run(['docker', 'exec', container, 'sh', '-ec',
                                'until curl -fs -o /dev/null http://localhost:6080/vnc.html; '
                                'do sleep .1; done'], check=True)
                env.start()
                for width in (375, 1280):
                    for theme in ('light', 'dark'):
                        # A hosted runner occasionally loses one /desktop asset
                        # request and the viewer stays on noVNC_loading. Retry
                        # the same assertions on a fresh page before failing.
                        for attempt in range(1, 4):
                            try:
                                capture(browser, env, baseline, phase, width, theme)
                                break
                            except Exception:
                                if attempt == 3:
                                    raise
                                print('retry', phase, width, theme, 'attempt', attempt, flush=True)
            finally:
                try:
                    env.stop()
                finally:
                    subprocess.run(['docker', 'rm', '-f', container], check=True)
        browser.close()


if __name__ == '__main__':
    compare(Path(sys.argv[1]).read_text(), sys.argv[2])
