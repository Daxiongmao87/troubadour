"""GitHub #23: the stakeholder can inspect the submitted verdicts and outputs."""

from pathlib import Path
import sys
import time

from journey_kit import Env
from playwright.sync_api import sync_playwright

MARKER = "audit-output: all 40 records imported"


def seed(store, uid, manager):
    store.claim_greeting(uid)
    now = time.time()
    waiting = store.project_add(uid, "Pending the agent", "Check the import", now)
    # A genuine completion claim still needs the manager after startup.
    store.project_set(waiting["id"], {"status": "review", "review_reason": "done-claimed"})
    review = store.project_add(uid, "Import audit", "Import all records", now, manager_chat_id=manager)
    store.events_append(manager, "user_message", {"text": "An unrelated private request"})
    store.events_append(manager, "tool_call", {"name": "shell", "args": {"cmd": "import-check"}, "call_id": "check"})
    store.events_append(manager, "tool_result", {"call_id": "check", "ok": True, "output": MARKER})
    store.project_submit(review["id"], {
        "summary": "Imported records.", "not_done": "No exports were requested.", "evidence": ["import-check"],
        "verdicts": [{"text": "Import all 40", "origin": "owner", "verdict": "met", "how": "Checked the import log"}],
        "evidence_detail": [{"cmd": 'shell {"cmd": "import-check"}', "out": MARKER, "ok": True}],
        "notes": [], "submitted_at": now,
    }, now)
    seed.project = review["id"]
    seed.peer = store.create_user("another-owner@example.test", "different-pass")


def run():
    env = Env(seed=seed).start()
    failures = []

    def check(label, condition):
        print(f"{'PASS' if condition else 'FAIL'} {label}")
        if not condition:
            failures.append(label)

    try:
        with env.session() as session:
            worker = session.get(f"{env.base}/api/projects/{seed.project}/events", timeout=10)
            response = session.get(f"{env.base}/api/projects/{seed.project}/checks", timeout=10)
            check("the worker transcript does not contain the manager's proof", worker.ok and MARKER not in worker.text)
            check("the submitted checks route contains real output and no unrelated manager messages",
                  response.ok and MARKER in response.text and "unrelated private request" not in response.text)
            check("the record exposes the original tool name and structured arguments",
                  response.ok and response.json()["events"][0]["payload"]
                  == {"name": "shell", "args": {"cmd": "import-check"}})
            ledger = session.get(f"{env.base}/api/projects/ledger", timeout=10).json()
            check("the ledger counts one manager review and one owner review separately",
                  ledger.get("manager_review") == 1 and ledger.get("awaiting") == 1)
            denied = session.get(f"{env.base}/api/projects/{seed.project}/checks", timeout=10,
                                 headers={"Cookie": f"tb_session={env.store.new_session(seed.peer)}"})
            check("another account cannot access the submission's evidence", denied.status_code == 404)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            Path("shots").mkdir(exist_ok=True)
            for width in (1280, 375):
                for theme in ("light", "dark"):
                    ctx = browser.new_context(viewport={"width": width, "height": 900}, service_workers="block")
                    ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
                    ctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
                    page = ctx.new_page()
                    page.goto(env.base)
                    page.locator('[data-tab="projects"]').click()
                    row = page.locator(f'.list-item[data-id="{seed.project}"]')
                    row.wait_for()
                    check(f"{width} {theme}: the agent and owner have distinct review groups",
                          page.locator('.group-title').filter(has_text='Needs your agent').count() == 1
                          and page.locator('.group-title').filter(has_text='Needs you to review').count() == 1)
                    check(f"{width} {theme}: the verdict shows the criterion, owner and how",
                          "Met · You asked: Import all 40" in row.inner_text()
                          and "Checked the import log" in row.inner_text())
                    output = row.get_by_text("Check output", exact=False).first
                    if output.count():
                        output.press("Enter")
                    check(f"{width} {theme}: the evidence disclosure shows output", row.get_by_text(MARKER, exact=True).is_visible())
                    page.screenshot(path=f"shots/project-checks-{width}-{theme}.png")
                    button = row.get_by_role("button", name="Manager's checks")
                    if button.count():
                        button.press("Enter")
                        page.get_by_role("dialog").wait_for()
                    check(f"{width} {theme}: the read-only checks dialog shows the correct result",
                          page.get_by_role("dialog").get_by_text(MARKER, exact=True).is_visible())
                    page.screenshot(path=f"shots/project-checks-modal-{width}-{theme}.png")
                    check(f"{width} {theme}: the evidence fits the viewport",
                          page.evaluate("document.documentElement.scrollWidth") == width)
                    ctx.close()
            browser.close()
    finally:
        env.stop()
    return bool(failures)


if __name__ == "__main__":
    sys.exit(run())
