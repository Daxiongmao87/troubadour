"""Update controls under the existing authenticated Settings page."""
from pathlib import Path
from playwright.sync_api import sync_playwright
from journey_kit import Env


def exercise(browser, env, width, theme):
    ctx = browser.new_context(viewport={'width': width, 'height': 840}, service_workers='block')
    ctx.add_cookies([{'name': 'tb_session', 'value': env.cookie, 'url': env.base}])
    ctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
    node = dict(id=42, name='Test laptop', os='linux', arch='x86_64', version='1.0.0',
                status='online', online=True, permissions={}, capabilities={},
                release=dict(state='available', version='1.1.0', notes='Improve reconnects.',
                             target='a' * 64))
    requests = []

    def install(route):
        requests.append(route.request.post_data_json)
        route.fulfill(json={**node, 'update': dict(phase='installing', version='1.1.0')})

    ctx.route('**/api/nodes', lambda route: route.fulfill(json={'nodes': [node]}))
    ctx.route('**/api/nodes/42/release', install)
    page = ctx.new_page()
    page.goto(env.base + '/#settings')
    panel = page.locator('.node-release')
    button = panel.locator('button')
    button.wait_for()
    assert '1.0.0' in panel.inner_text() and '1.1.0' in panel.inner_text()
    panel.locator('summary').click()
    assert 'Improve reconnects.' in panel.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    Path('shots').mkdir(exist_ok=True)
    page.locator('.node-card').screenshot(path=f'shots/node-release-{width}-{theme}.png')
    button.click()
    panel.locator('progress').wait_for()
    assert requests == [{'target': 'a' * 64}] and not button.is_visible()
    print('PASS', width, theme, 'installed and available, notes, owner request and progress')
    for fields, label, retry in [
        (dict(online=False), 'Offline', False),
        (dict(release={'state': 'incompatible'}), 'incompatible', False),
        (dict(update=dict(phase='failed', version='1.1.0')), 'failed', True),
        (dict(version='1.1.0', release={'state': 'current'},
              update=dict(phase='installed', version='1.1.0')), 'Verified', False),
    ]:
        panel.evaluate('(p,n)=>p.paint(n)', {**node, **fields})
        assert label in panel.inner_text() and button.is_visible() == retry, panel.inner_text()
    print('PASS', width, theme, 'offline, incompatible, retry and verified states')
    ctx.close()


if __name__ == '__main__':
    env = Env().start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width in (375, 1280):
                for theme in ('light', 'dark'):
                    exercise(browser, env, width, theme)
            browser.close()
    finally:
        env.stop()
