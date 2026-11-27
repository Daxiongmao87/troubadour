"""gh #36 regression: feed card taps deep-link to the originating chat.

Pins:
  1. a feed row stored with chat_id navigates to THAT chat (its stored
     bubble is on screen, chat tab active);
  2. control: a row without chat_id only marks seen (stays on Feed);
  3. control: a row whose chat no longer exists stays on Feed and still
     marks seen (the guard must not dead-end the click).
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = os.environ.get("TB_PORT", "8921")
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8922"))
EMAIL = f"dl{int(time.time())}@x.io"
PASSWORD = "dl-pass-1"

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{str(detail)[:110]}]"
                                                  if detail else ""))


def write_stub(tmp):
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text('#!/usr/bin/env bash\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def wait_for(pred, secs=12.0, step=0.3):
    end = time.time() + secs
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


def main():
    tmp = Path(tempfile.mkdtemp(prefix="tb36-"))
    stub = write_stub(tmp)
    db_path = tmp / "d.db"
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(db_path),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_SUBAGENT_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        for _ in range(80):
            try:
                if requests.get(f"{BASE}/", timeout=1).status_code < 500:
                    break
            except requests.ConnectionError:
                time.sleep(0.25)
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": EMAIL, "password": PASSWORD}, timeout=10)
        check("register", r.status_code == 201, r.text[:80])
        chat_a = s.post(f"{BASE}/api/chats", json={"title": "Target A"},
                        timeout=10).json()["id"]
        s.post(f"{BASE}/api/chats", json={"title": "Other B"}, timeout=10)

        sys.path.insert(0, str(ROOT))
        os.environ.update({k: env[k] for k in env
                           if k.startswith("TROUBADOUR_")})
        os.environ["TROUBADOUR_DB_PATH"] = str(db_path)
        from server import db as dbmod
        store = dbmod.Store(str(db_path))
        store.events_append(chat_a, "user_message",
                            {"text": "deeplink-target-unique"})
        con = sqlite3.connect(str(db_path))
        uid = con.execute("SELECT id FROM users WHERE email=?",
                          (EMAIL,)).fetchone()[0]
        con.close()
        store.feed_add(uid, "work_done", "deep-link-me", "did the thing",
                       chat_id=chat_a, important=True)
        store.feed_add(uid, "found", "no-chat-row", "no origin",
                       important=True)
        store.feed_add(uid, "found", "ghost-chat-row", "deleted origin",
                       chat_id=999999, important=True)

        cookie = s.cookies.get("tb_session")
        with sync_playwright() as p:
            br = p.chromium.launch()
            pg = br.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
            pg.goto(BASE, wait_until="domcontentloaded")
            pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                        cookie)
            pg.goto(BASE, wait_until="networkidle")
            pg.locator(".tab[data-tab='feed']").click()
            ok = wait_for(lambda: pg.locator(".feed-row").count() >= 3)
            check("feed rendered", ok,
                  f"rows={pg.locator('.feed-row').count()}")

            # 1. chat-origin row deep-links to that chat
            pg.locator(".feed-row:has-text('deep-link-me')").first.click()
            ok = wait_for(lambda: pg.locator(
                ".bubble:has-text('deeplink-target-unique')").count() >= 1)
            check("row click opens the originating chat", ok)
            check("chat tab is active after deep-link",
                  pg.locator(".tab[data-tab='chat'].is-active").count() == 1)
            pg.screenshot(path="/tmp/tb36-deeplink.png")

            # back to feed; 2. control: chat-less row does not navigate
            pg.locator(".tab[data-tab='feed']").click()
            pg.wait_for_timeout(500)
            pg.locator(".feed-row:has-text('no-chat-row')").first.click()
            pg.wait_for_timeout(700)
            check("control: chat-less row stays on Feed",
                  pg.locator(".tab[data-tab='feed'].is-active").count() == 1)
            seen = s.get(f"{BASE}/api/feed", timeout=10).json()["items"]
            check("control: chat-less row still marks seen",
                  any(i["title"] == "no-chat-row" and i.get("seen_at")
                      for i in seen))

            # 3. control: unknown chat stays on Feed, marks seen (guard)
            pg.locator(".feed-row:has-text('ghost-chat-row')").first.click()
            pg.wait_for_timeout(700)
            check("control: unknown-chat row stays on Feed",
                  pg.locator(".tab[data-tab='feed'].is-active").count() == 1)
            seen2 = s.get(f"{BASE}/api/feed", timeout=10).json()["items"]
            check("control: unknown-chat row marks seen",
                  any(i["title"] == "ghost-chat-row" and i.get("seen_at")
                      for i in seen2))
            br.close()
    finally:
        srv.terminate()

    fails = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}" +
          (f" -> {fails}" if fails else ""))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
