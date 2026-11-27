"""gh #22 regression: Ideas/Goals are companion context, not detours.

Mechanism pinned (web/app.js ideaCard go.onclick + tab scroll memory):
  1. "Let's do it" no longer navigates — you stay on Ideas (pre-fix:
     state.view = 'chat' hijacked the browse position).
  2. The send reports via a toast carrying an "Open chat" action —
     navigation becomes user-choice, not a side effect.
  3. The message still lands in the chat (delivery unchanged — the
     control that proves the fix removed navigation, not sending).
  4. Tab scroll memory: scrolling Ideas then visiting Chat (tab click
     OR a sidebar thread click, which forces chat) and returning
     restores the position (pre-fix: fresh list at 0).
Negative controls: Ideas renders the cards; the pre-fix path also
delivered the message — checks 1/2/4 are what distinguish.
"""
import json
import os
import subprocess
import sys
import time

import requests
from _boot import wait_up
from playwright.sync_api import sync_playwright

from _tbbase import base  # noqa: E402
BASE = base()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8096"))
STEPS = [{"role": "assistant", "content": "ok"}]

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail[:90]}]" if detail else ""))


def wait_for(pred, secs=10.0, step=0.3):
    end = time.time() + secs
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


def tab_top(pg):
    return pg.evaluate("() => document.querySelector('.content').scrollTop")


def main():
    ts = int(time.time())
    env = dict(os.environ, FAKE_STEPS=json.dumps(STEPS))
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "scripts.fake_llm:app",
         "--port", str(FAKE_PORT), "--log-level", "warning"],
        cwd=ROOT, env=env)
    wait_up(FAKE_PORT)
    try:
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": f"ki22{ts}@x.io", "password": "pass-123"},
                   timeout=10)
        assert r.status_code == 201, r.text
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-22", "model": "fake", "policy": "standard"},
            timeout=10)
        chat = s.post(f"{BASE}/api/chats", json={"title": "KI22"},
                      timeout=10).json()
        cid = chat.get("id") or chat.get("chat_id")
        for n in range(24):
            s.post(f"{BASE}/api/ideas", json={
                "title": f"idea{n:02d} with a reasonably long descriptive title",
                "body": "filler body " * 6}, timeout=10)

        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_context(bypass_csp=True, viewport={"width": 1280, "height": 800}).new_page()
            pg.goto(BASE, wait_until="domcontentloaded")
            pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                        s.cookies.get("tb_session"))
            pg.goto(BASE, wait_until="networkidle")

            pg.locator(".thread__title:has-text('KI22')").first.click()
            time.sleep(1.0)
            pg.locator(".tab[data-tab='ideas']").click()
            pg.wait_for_selector(".card__title", timeout=8000)
            check("neg control: ideas list renders",
                  pg.locator(".card__title:has-text('idea00')").count() >= 1)

            pg.evaluate("() => { document.querySelector('.content')"
                        ".scrollTop = 600; }")
            time.sleep(0.4)
            check("scroll position settable (control)", tab_top(pg) >= 550,
                  f"top={tab_top(pg)}")

            # The list is newest first, so the first card is the newest idea, whichever that is.
            first_idea = (pg.locator(".card:has(button:has-text(\"Let's do it\")) .card__title")
                          .first.text_content() or "").split()[0]
            pg.locator(".card button:has-text(\"Let's do it\")").first.click()
            time.sleep(1.5)
            check("'Let's do it' keeps you on Ideas",
                  pg.locator(".tab[data-tab='ideas'].is-active").count() == 1,
                  f"top={tab_top(pg)}")
            # gh #69: the click now opens the graduation modal and the
            # chat send happens on confirm; the no-navigation contract
            # above is unchanged by the modal.
            pg.wait_for_selector(".modal__card", timeout=4000)
            pg.locator(".modal__card .btn--primary").click()
            act = wait_for(lambda:
                           pg.locator(".toast__action:has-text('Open chat')"
                                      ":visible").count() >= 1, 6)
            check("toast offers Open chat action", act)

            landed = wait_for(lambda: any(
                e.get("type") == "user_message"
                and first_idea in str(e.get("payload", {}).get("text", ""))
                for e in s.get(f"{BASE}/api/chats/{cid}/events",
                               timeout=5).json()), 40)   # 12 s was too tight at load 40
            diag = ""
            if not landed:      # say where the message went, for whoever reads the failure
                for c in s.get(f"{BASE}/api/chats", timeout=5).json():
                    evs = s.get(f"{BASE}/api/chats/{c['id']}/events", timeout=5).json()
                    diag += f" chat {c['id']} ({c.get('title')!r}): {[e['type'] for e in evs][-4:]};"
                diag += f" UI chat={pg.evaluate('state.chatId')} ws={pg.evaluate('state.ws && state.ws.readyState')}"
            if diag:
                print("DIAG", diag, flush=True)
            check("message still delivered to chat", landed, diag)

            if act:
                pg.locator(".toast__action:has-text('Open chat')").first.click()
                check("toast action navigates to chat", wait_for(
                    lambda: pg.locator(".tab[data-tab='chat'].is-active")
                    .count() == 1, 5))

            pg.locator(".tab[data-tab='ideas']").click()
            pg.wait_for_selector(".card__title", timeout=8000)
            pg.evaluate("() => { document.querySelector('.content')"
                        ".scrollTop = 620; }")
            time.sleep(0.4)
            pg.locator(".tab[data-tab='feed']").click()
            time.sleep(0.6)
            pg.locator(".tab[data-tab='ideas']").click()
            pg.wait_for_selector(".card__title", timeout=8000)
            time.sleep(0.5)
            check("scroll restored after tab round-trip",
                  tab_top(pg) >= 570, f"top={tab_top(pg)}")

            pg.evaluate("() => { document.querySelector('.content')"
                        ".scrollTop = 640; }")
            time.sleep(0.4)
            pg.locator(".thread__title:has-text('KI22')").first.click()
            time.sleep(0.8)
            pg.locator(".tab[data-tab='ideas']").click()
            pg.wait_for_selector(".card__title", timeout=8000)
            time.sleep(0.5)
            check("scroll restored after thread-click detour",
                  tab_top(pg) >= 590, f"top={tab_top(pg)}")
            b.close()
    finally:
        proc.terminate()
    print(f"TOTAL {sum(results)}/{len(results)}")
    return 0 if all(results) and results else 1


if __name__ == "__main__":
    sys.exit(main())
