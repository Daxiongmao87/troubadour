"""Regression: gh #35 + gh #64 - machine transcripts do not crowd the
sidebar, and they are the ONLY thing the sidebar hides.

A subagent's transcript (POST /api/chats kind='agent') is the agent's
working record, not a user conversation: by default the sidebar shows
the anchored main thread and the user's own ``side`` chats, never the
agent's. One transparency toggle in the sidebar foot reveals them; the
choice persists per browser via localStorage.

gh #64 cut this suite over. Before it the transcript was stamped
``side``, so the suite pinned ``side`` as the hidden kind and the
toggle ended up hiding the user's own threads.

Pins the contract at the layer where the defect lived (client-side list
rendering). Negative controls are load-bearing: the API MUST still return
the agent chat (else "hidden" passes vacuously through a server filter),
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

from _tbbase import base  # noqa: E402
BASE = base()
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
    own_chat = s.post(f"{BASE}/api/chats",
                      json={"title": "Own one", "kind": "side"}).json()
    machine = s.post(f"{BASE}/api/chats",
                     json={"title": "Machine one", "kind": "agent"}).json()
    check("API creates kind=agent", machine.get("kind") == "agent",
          str(machine)[:120])

    listed = s.get(f"{BASE}/api/chats").json()
    ids = {c["id"]: c.get("kind") for c in listed}
    check("control: API lists the agent chat too",
          main_chat["id"] in ids and machine["id"] in ids
          and ids[machine["id"]] == "agent", str(ids))
    check("gh #64 control: the user's own side chat exists",
          ids.get(own_chat["id"]) == "side", str(ids))

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(bypass_csp=True, viewport={"width": 1280, "height": 800})
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)[:120]))
        page.goto(BASE, wait_until="domcontentloaded")
        page.evaluate("c => document.cookie = 'tb_session=' + c + '; path=/'",
                      cookie)
        page.goto(BASE, wait_until="networkidle")
        page.wait_for_selector(".sidebar__list .thread__title", timeout=8000)
        ts = titles(page)
        check("hidden by default",
              "Main one" in ts and "Machine one" not in ts, str(ts))
        check("gh #64: the user's own side chat is never hidden",
              "Own one" in ts, str(ts))
        check("toggle present", "agent chats: hidden" in foot_text(page),
              foot_text(page)[:80])

        page.click(".sidebar__foot >> text=agent chats")
        page.wait_for_function(
            "() => [...document.querySelectorAll('.thread__title')]"
            ".some(n => n.textContent === 'Machine one')")
        ts = titles(page)
        check("toggle reveals the agent transcript",
              "Machine one" in ts and "Own one" in ts, str(ts))

        page.reload(wait_until="networkidle")
        page.wait_for_selector(".sidebar__list .thread__title", timeout=8000)
        ts = titles(page)
        check("shown choice persists across reload", "Machine one" in ts,
              str(ts))
        check("toggle label follows state",
              "agent chats: shown" in foot_text(page))

        page.click(".sidebar__foot >> text=agent chats")
        page.wait_for_function(
            "() => ![...document.querySelectorAll('.thread__title')]"
            ".some(n => n.textContent === 'Machine one')")
        page.reload(wait_until="networkidle")
        page.wait_for_selector(".sidebar__list .thread__title", timeout=8000)
        ts = titles(page)
        check("hidden choice persists across reload", "Machine one" not in ts,
              str(ts))
        check("hiding the transcript never hides the user's thread",
              "Own one" in ts, str(ts))
        check("no page errors", not errors, "; ".join(errors))

        # A fresh session for the auto-open guard, repinned under the
        # gh #48 anchor contract and the gh #64 taxonomy: every account
        # carries a visible anchor, so "#35 boot with nothing selected"
        # is unreachable -- what MUST still hold is that boot lands on
        # the anchor, never on the hidden agent transcript.
        s2 = requests.Session()
        cookie2, why2 = login(s2, f"sideonly{TS}", "pw-side-2")
        check("register transcript-only user", bool(cookie2), why2)
        r = s2.post(f"{BASE}/api/chats",
                    json={"title": "Only machine", "kind": "agent"})
        check("API creates the only-chat as agent",
              r.json().get("kind") == "agent", str(r.json())[:120])
        listed2 = s2.get(f"{BASE}/api/chats").json()
        anchor_id = next(c["id"] for c in listed2
                         if c.get("kind") == "assistant")
        machine_id = r.json().get("id")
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
        check("boot opens the anchor, never the hidden transcript",
              hidden_open == anchor_id and hidden_open != machine_id
              and n_rows == 1,
              f"chatId={hidden_open} anchor={anchor_id} "
              f"machine={machine_id} rows={n_rows}")
        browser.close()

    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{'FAIL ' + str(bad) if bad else 'ALL PASS'} "
          f"({len(RESULTS)} checks)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
