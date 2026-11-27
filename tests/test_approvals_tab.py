"""gh #32 regression: the Approvals tab is actionable and badged.

Mechanism pinned (web/app.js drawApprovals + badge plumbing):
  1. A pending approval row carries act buttons (pre-fix: chip only —
     deciding required hunting the source chat while the turn blocked
     forever on the approval gate).
  2. The Approvals tab shows a pending-count badge and the document
     title becomes "(N) Troubadour" while N > 0.
  3. Acting from the tab resolves server-side (decision persists) and
     releases the blocked turn (assistant_message appears).
  4. Negative controls (hold pre- AND post-fix — they prove the checks
     above are not vacuous): a fresh account with no approvals has NO
     visible badge and a plain title; a RESOLVED row carries NO buttons.
Drives a real pending approval via fake LLM + cautious policy.
"""
import asyncio
import json
import os
import subprocess
import sys
import time

import requests
from _boot import wait_up
import websockets
from playwright.sync_api import sync_playwright

from _tbbase import base  # noqa: E402
BASE = base()


def _free_port() -> int:
    """OS-assigned free port; a fixed default once collided with a foreign
    uvicorn on 8097 and killed this suite at startup (P=0 = crash, not red)."""
    import socket
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "0")) or _free_port()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STEPS = [
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {
            "name": "shell",
            "arguments": json.dumps({"cmd": "echo hi"})}}]},
    {"role": "assistant", "content": "Approved and done."},
]

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail[:90]}]" if detail else ""))


def wait_for(pred, secs=15.0, step=0.4):
    end = time.time() + secs
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


def raise_approval(s, chat_id):
    """WS-drive one message; return the approval_id, leave it pending."""
    async def run():
        url = f"{BASE.replace('http', 'ws')}/ws/chat/{chat_id}"
        cookie = s.cookies.get("tb_session", "")
        async with websockets.connect(
                url, additional_headers={"Cookie": f"tb_session={cookie}"}) as ws:
            end = time.time() + 4
            while time.time() < end:
                try:
                    await asyncio.wait_for(ws.recv(), timeout=0.3)
                except asyncio.TimeoutError:
                    break
            await ws.send(json.dumps({"type": "user_message", "text": "echo hi"}))
            end = time.time() + 30
            while time.time() < end:
                ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                if ev.get("type") == "approval_request":
                    return ev.get("payload", ev).get("approval_id")
        return None

    return asyncio.run(run())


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
                   json={"email": f"ap32{ts}@x.io", "password": "pass-123"},
                   timeout=10)
        assert r.status_code == 201, r.text
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-32", "model": "fake", "policy": "cautious"},
            timeout=10)
        chat = s.post(f"{BASE}/api/chats", json={"title": "AP32"},
                      timeout=10).json()
        cid = chat.get("id") or chat.get("chat_id")

        fresh = requests.Session()
        fresh.post(f"{BASE}/api/register",
                   json={"email": f"ap32f{ts}@x.io", "password": "pass-123"},
                   timeout=10)

        aid = raise_approval(s, cid)
        check("pending approval raised", aid is not None, str(aid))

        with sync_playwright() as p:
            b = p.chromium.launch()

            nc = b.new_context(bypass_csp=True, viewport={"width": 1280, "height": 800})
            pg0 = nc.new_page()
            pg0.goto(BASE, wait_until="domcontentloaded")
            pg0.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                         fresh.cookies.get("tb_session"))
            pg0.goto(BASE, wait_until="networkidle")
            time.sleep(1.0)
            check("neg control: fresh account has NO badge",
                  pg0.locator(".tab__badge:visible").count() == 0)
            check("neg control: fresh account title plain",
                  pg0.title() == "Troubadour", pg0.title())
            nc.close()

            pg = b.new_context(bypass_csp=True, viewport={"width": 1280, "height": 800}).new_page()
            pg.goto(BASE, wait_until="domcontentloaded")
            pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                        s.cookies.get("tb_session"))
            pg.goto(BASE, wait_until="networkidle")

            badge_ok = wait_for(lambda:
                                pg.locator(".tab__badge:visible").count() >= 1
                                and "1" in pg.locator(
                                    ".tab__badge:visible").first.inner_text(),
                                15)
            check("badge shows pending count", badge_ok,
                  "no badge" if not badge_ok else
                  pg.locator(".tab__badge:visible").first.inner_text())
            title_ok = wait_for(lambda: pg.title().startswith("(1)"), 8)
            check("document.title carries pending count", title_ok, pg.title())

            pg.locator(".tab[data-tab='approvals']").click()
            row = pg.locator(".list-item:has-text('pending')").first
            row.wait_for(timeout=8000)
            n_btn = row.locator("button").count()
            check("pending row has act buttons", n_btn >= 2, f"{n_btn} buttons")

            acted = n_btn >= 2
            if acted:
                row.locator("button:text-is('Allow')").click()
            resolved = acted and wait_for(lambda: any(
                a.get("id") == aid and a.get("status") != "pending"
                and a.get("decision") == "allow_once"
                for a in s.get(f"{BASE}/api/approvals", timeout=5).json()))
            check("acting from the tab resolves server-side", resolved)
            done = acted and wait_for(lambda: any(
                e.get("type") == "assistant_message"
                for e in s.get(f"{BASE}/api/chats/{cid}/events",
                               timeout=5).json()), 20)
            check("blocked turn released after decision", done)
            # gh #36 gave the Feed tab its own .tab__badge, and the
            # gate posts a needs_you Feed item on every approval, so
            # a page-wide zero is unachievable by design: the check
            # owns the approvals badge + title (setApprovalBadge
            # writes both as one unit).
            cleared = acted and wait_for(lambda:
                                         pg.locator(
                                             "[data-tab='approvals']"
                                             " .tab__badge:visible"
                                         ).count() == 0
                                         and pg.title() == "Troubadour", 15)
            check("badge and title clear after resolve", cleared, pg.title())
            feed_badge = pg.locator(
                "[data-tab='feed'] .tab__badge:visible").count()
            check("neg control: Feed keeps its needs_you badge (#36)",
                  feed_badge >= 1, f"feed_badges={feed_badge}")

            time.sleep(0.5)
            row2 = pg.locator(".list-item:has-text('allow_once')").first
            check("neg control: resolved row has NO buttons",
                  (not acted) or row2.locator("button").count() == 0)
            b.close()
    finally:
        proc.terminate()
    print(f"TOTAL {sum(results)}/{len(results)}")
    return 0 if all(results) and results else 1


if __name__ == "__main__":
    sys.exit(main())
