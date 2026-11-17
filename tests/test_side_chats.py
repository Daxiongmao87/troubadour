"""Regression: gh #35 - subagent 'side' chats must not crowd the sidebar.

A machine-created chat (POST /api/chats kind='side') is transcript
transparency, not a user conversation: by default the sidebar shows the
assistant anchor and 'kind':'main' chats, never side ones. One
transparency toggle in the sidebar foot reveals them; the choice
persists per browser via localStorage.

Pins the contract at the layer where the defect lived (client-side list
rendering). Negative controls are load-bearing: the API MUST still return
the side chat (else "hidden" passes vacuously through a server filter),
and toggling MUST reveal it (else "hidden" passes vacuously through a
missing row).

Script-style like the other tests/: PASS/FAIL per check, exit non-zero on
any FAIL. Needs a running server ($TB_BASE, default 127.0.0.1:8123).
"""
from __future__ import annotations

import os
import sys
import time

import requests
from playwright.sync_api import sync_playwright

BASE = os.environ.get("TB_BASE", "http://127.0.0.1:8123")
TS = int(time.time())
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


def titles(page) -> list[str]:
    return page.eval_on_selector_all(
        ".thread__title", "ns => ns.map(n => n.textContent)")


def foot_text(page) -> str:
    return page.eval_on_selector(".sidebar__foot", "n => n.textContent")


def login(s: requests.Session, user: str, pw: str) -> tuple[str | None, str]:
    r = s.post(f"{BASE}/api/register",
               json={"email": f"{user}@x.io", "password": pw}, timeout=10)
    if r.status_code != 201:
        return None, f"{r.status_code} {r.text[:120]}"
    return s.cookies.get("tb_session"), "ok"


def main() -> int:
    s = requests.Session()
    cookie, why = login(s, f"side{TS}", "pw-side-1")
    check("register user", bool(cookie), why)
    if not cookie:
        return 1

    main_chat = s.post(f"{BASE}/api/chats", json={"title": "Main one"}).json()
    side_chat = s.post(f"{BASE}/api/chats",
                       json={"title": "Side one", "kind": "side"}).json()
    check("API creates kind=side", side_chat.get("kind") == "side",
          str(side_chat)[:120])

    listed = s.get(f"{BASE}/api/chats").json()
    ids = {c["id"]: c.get("kind") for c in listed}
    check("control: API lists the side chat too",
          main_chat["id"] in ids and side_chat["id"] in ids
          and ids[side_chat["id"]] == "side", str(ids))

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1280, "height": 800})
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)[:120]))
        page.goto(BASE, wait_until="domcontentloaded")
        page.evaluate("c => document.cookie = 'tb_session=' + c + '; path=/'",
                      cookie)
        page.goto(BASE, wait_until="networkidle")
        page.wait_for_selector(".sidebar__list .thread__title", timeout=8000)
        ts = titles(page)
        check("hidden by default", "Main one" in ts and "Side one" not in ts,
              str(ts))
        check("toggle present", "agent chats: hidden" in foot_text(page),
              foot_text(page)[:80])

        page.click(".sidebar__foot >> text=agent chats")
        page.wait_for_function(
            "() => [...document.querySelectorAll('.thread__title')]"
            ".some(n => n.textContent === 'Side one')")
        ts = titles(page)
        check("toggle reveals the side chat",
              "Side one" in ts and "Main one" in ts, str(ts))

        page.reload(wait_until="networkidle")
        page.wait_for_selector(".sidebar__list .thread__title", timeout=8000)
        ts = titles(page)
        check("shown choice persists across reload", "Side one" in ts,
              str(ts))
        check("toggle label follows state",
              "agent chats: shown" in foot_text(page))

        page.click(".sidebar__foot >> text=agent chats")
        page.wait_for_function(
            "() => ![...document.querySelectorAll('.thread__title')]"
            ".some(n => n.textContent === 'Side one')")
        page.reload(wait_until="networkidle")
        page.wait_for_selector(".sidebar__list .thread__title", timeout=8000)
        ts = titles(page)
        check("hidden choice persists across reload", "Side one" not in ts,
              str(ts))
        check("no page errors", not errors, "; ".join(errors))

        # A fresh session for the auto-open guard, repinned under the
        # gh #48 anchor contract: every account carries a visible
        # anchor, so "#35 boot with nothing selected" is unreachable —
        # what MUST still hold is that boot lands on the anchor, never
        # on the hidden side chat behind an anchor-only sidebar.
        s2 = requests.Session()
        cookie2, why2 = login(s2, f"sideonly{TS}", "pw-side-2")
        check("register side-only user", bool(cookie2), why2)
        r = s2.post(f"{BASE}/api/chats",
                    json={"title": "Only side", "kind": "side"})
        check("API creates the only-chat as side",
              r.json().get("kind") == "side", str(r.json())[:120])
        listed2 = s2.get(f"{BASE}/api/chats").json()
        anchor_id = next(c["id"] for c in listed2
                         if c.get("kind") == "assistant")
        side_id = r.json().get("id")
        page2 = ctx.new_page()
        page2.goto(BASE, wait_until="domcontentloaded")
        page2.evaluate(
            "c => document.cookie = 'tb_session=' + c + '; path=/'", cookie2)
        page2.goto(BASE, wait_until="networkidle")
        page2.wait_for_function(
            "() => typeof state !== 'undefined' && state.user !== null",
            timeout=8000)
        hidden_open = page2.evaluate("state.chatId")
        n_rows = page2.eval_on_selector_all(
            ".thread__title", "ns => ns.length")
        check("boot opens the anchor, never the hidden side chat",
              hidden_open == anchor_id and hidden_open != side_id
              and n_rows == 1,
              f"chatId={hidden_open} anchor={anchor_id} "
              f"side={side_id} rows={n_rows}")
        browser.close()

    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{'FAIL ' + str(bad) if bad else 'ALL PASS'} "
          f"({len(RESULTS)} checks)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
