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


def check(browser, width):
    env = Env(seed=seed)
    (env.tmp / 'sand' / str(env.uid) / 'config').mkdir(parents=True, exist_ok=True)
    ctx = browser.new_context(viewport={'width': width, 'height': 812}, service_workers="block")
    try:
        env.start()
        ctx.add_cookies([{'name': 'tb_session', 'value': env.cookie, 'url': env.base}])
        page = ctx.new_page()
        page.goto(env.base)
        page.locator('.composer__ta').wait_for()
        page.evaluate("nav('settings')")
        panel = page.locator('.event-tasks')
        expect(panel).to_contain_text("Watch <release> announcements")
        expect(panel).to_contain_text("Local listener ready")
        expect(panel).to_contain_text("Run #1 · failed")
        expect(panel).to_contain_text("1 failed or interrupted run")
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
        print("PASS", width, "device notification category applied")
        panel.scroll_into_view_if_needed()
        assert panel.evaluate("el => el.scrollWidth <= el.clientWidth")
        page.screenshot(path=str(Path('shots') / f'event-tasks-{width}.png'))
        print('PASS', width, 'listener, status, failure and account isolation')
        panel.get_by_role('button', name='Pause').click()
        expect(panel).to_contain_text('Paused')
        assert env.store.trigger_list(env.uid)[0]['active'] == 0
        panel.get_by_role('button', name='Resume').click()
        expect(panel).to_contain_text('Active')
        assert env.store.trigger_list(env.uid)[0]['active'] == 1
        panel.get_by_role('button', name='Delete').click()
        page.locator('.modal__card').get_by_text('Cancel', exact=True).click()
        assert env.store.trigger_list(env.uid)
        panel.get_by_role('button', name='Delete').click()
        page.locator('.modal__card').get_by_text('Delete', exact=True).click()
        expect(panel).to_contain_text('Ask in chat')
        assert not env.store.trigger_list(env.uid)
        print('PASS', width, 'pause, resume, cancel, delete')
    finally:
        ctx.close()
        env.stop()


if __name__ == '__main__':
    os.environ.update(TROUBADOUR_EVENT_PAYLOAD_BYTES='512', TROUBADOUR_EVENT_PENDING='2',
                      TROUBADOUR_EVENT_PER_MINUTE='2')
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (375, 1280):
            check(browser, width)
        browser.close()
