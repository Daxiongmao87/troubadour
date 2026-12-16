"""Event task management in Settings with real account cookies and SQLite."""
import os
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright, expect

from server.storage.triggers import IntakePolicy


def seed(db, uid, chat):
    db.claim_greeting(uid)
    tid, cap = db.trigger_create(uid, "Watch <release> announcements")
    db.event_receive(uid, tid, cap, "arrival", b'{"private":"payload-hidden"}',
                     IntakePolicy(512, 2, 2))
    task = db.event_claim(uid)
    db.event_finish(uid, task["run_id"], "failed")
    other = db.create_user("another@example.org", "trigger-test-pass")
    db.trigger_create(other, "Other account task")


def check(browser, width, theme):
    env = Env(seed=seed, steps=[{"content": "Sample received [notify: none]"}])
    (env.tmp / 'sand' / str(env.uid) / 'config').mkdir(parents=True, exist_ok=True)
    ctx = browser.new_context(viewport={'width': width, 'height': 812}, service_workers="block")
    try:
        env.start()
        ctx.add_cookies([{'name': 'tb_session', 'value': env.cookie, 'url': env.base}])
        page = ctx.new_page()
        page.add_init_script(f"localStorage.setItem('tb-theme','{theme}')")
        page.goto(env.base)
        page.locator('.composer__ta').wait_for()
        page.evaluate("nav('settings')")
        panel = page.locator('.event-tasks')
        expect(panel).to_contain_text("Watch <release> announcements")
        expect(panel).to_contain_text("Local listener ready")
        expect(panel).to_contain_text("Run #1 · failed")
        expect(panel).to_contain_text("1 failed or interrupted run")
        assert page.evaluate("document.documentElement.classList.contains('dark')") == (theme == 'dark')
        url = env.base + '/api/triggers'
        body = ctx.request.get(url).text()
        assert all(key not in body for key in ('Other account', 'payload-hidden', 'cap_hash'))
        assert ctx.request.put(url + '/2', data={'active': False}).status == 404
        assert ctx.request.delete(url + '/2').status == 404
        assert ctx.request.put(url + '/1', data={'active': 'false'}).status == 400
        assert ctx.request.put(url + '/1', data={'active': True, 'prompt': 'change'}).status == 400
        env.store.feed_add(env.uid, "digest", "Event task", "Release", important=True)
        poll = env.base + '/api/notifications?since=1'
        items = ctx.request.get(poll).json()['items']
        assert any(r['category'] == 'scheduled_updates' for r in items)
        assert ctx.request.put(env.base + '/api/notifications/preferences',
                               data={'categories': {'scheduled_updates': False}}).ok
        assert not any(r['category'] == 'scheduled_updates' for r in ctx.request.get(poll).json()['items'])
        print("PASS", width, theme, "device notification category applied")
        panel.scroll_into_view_if_needed()
        assert panel.evaluate("el => el.scrollWidth <= el.clientWidth")
        page.screenshot(path=str(Path('shots') / f'event-tasks-{width}-{theme}.png'))
        print('PASS', width, theme, 'listener, status, failure and account isolation')
        panel.get_by_role('button', name='Pause').click()
        expect(panel).to_contain_text('Paused')
        assert env.store.trigger_list(env.uid)[0]['active'] == 0
        probe = panel.get_by_role('button', name='Test', exact=True)
        expect(probe).to_be_disabled()
        test = url + '/1/test'
        data = {'request_id': 'a' * 32}
        assert ctx.request.post(test, data=data).status == 409
        assert ctx.request.post(url + '/2/test', data=data).status == 404
        assert ctx.request.post(test, data=data | {'prompt': 'override'}).status == 400
        assert ctx.request.post(test, data={'request_id': 'invalid'}).status == 400
        panel.get_by_role('button', name='Resume').click()
        expect(panel).to_contain_text('Active')
        assert env.store.trigger_list(env.uid)[0]['active'] == 1
        probe.click()
        page.locator('.modal__card').get_by_text('Cancel', exact=True).click()
        assert env.store.trigger_status(env.uid)['items'][0]['last_run'] == 1
        probe.click()
        with page.expect_response(test) as result:
            page.locator('.modal__card').get_by_text('Run test', exact=True).click()
        response = result.value
        assert response.status == 202 and response.json() == {'run_id': 2}
        assert ctx.request.post(test, data=response.request.post_data_json).json() == response.json()
        assert ctx.request.post(test, data=data).status == 429
        # Refresh as a user would until the accepted run finishes. The
        # Playwright predicate must inspect the DOM synchronously.
        page.wait_for_function("""() => {
            const panel = document.querySelector('.event-tasks');
            if (panel.textContent.includes('Run #2 · done')) return true;
            panel.querySelector('.event-tasks__head button').click();
            return false;
        }""", polling=500)
        expect(panel).to_contain_text('Run #2 · done')
        print('PASS', width, theme, 'confirmed test, deduplication and evaluation')
        panel.get_by_role('button', name='Delete').click()
        page.locator('.modal__card').get_by_text('Cancel', exact=True).click()
        assert env.store.trigger_list(env.uid)
        panel.get_by_role('button', name='Delete').click()
        page.locator('.modal__card').get_by_text('Delete', exact=True).click()
        expect(panel).to_contain_text('Ask in chat')
        assert not env.store.trigger_list(env.uid)
        print('PASS', width, theme, 'pause, resume, cancel, delete')
        _, key = env.store.webhook_create(env.uid, 'Incoming hook')
        panel.get_by_role('button', name='Refresh').click()
        expect(panel).to_contain_text('Signed webhook')
        expect(panel).not_to_contain_text('Local listener unavailable')
        assert key not in ctx.request.get(url).text()
        tid, _ = env.store.trigger_create(env.uid, 'Incoming stream')
        env.store.listener_add(env.uid, tid, {'mode': 'sse', 'url': 'https://test.invalid/events'})
        env.store.listener_log(tid, 'disconnected', 60)
        panel.get_by_role('button', name='Refresh').click()
        expect(panel).to_contain_text('Event stream')
        expect(panel).to_contain_text('disconnected')
        expect(panel).to_contain_text('Retry after')
        assert 'test.invalid' not in ctx.request.get(url).text()
        print('PASS', width, theme, 'webhook, stream lifecycle and retry')
    finally:
        ctx.close()
        env.stop()


if __name__ == '__main__':
    os.environ.update(TROUBADOUR_EVENT_PAYLOAD_BYTES='512', TROUBADOUR_EVENT_PENDING='2',
                      TROUBADOUR_EVENT_PER_MINUTE='2')
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (375, 1280):
            for theme in ('light', 'dark'):
                check(browser, width, theme)
        browser.close()
