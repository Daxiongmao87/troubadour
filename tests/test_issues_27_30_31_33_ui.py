"""Regression & 4-viewport visual QA for issues #27, #30, #31, and #33.

- #27: sidebar tap caches loaded chats (no events?after=0 on revisit), lands at
  bottom when new content arrived, preserves middle scroll when nothing is new.
- #30: live streaming machinery (thinking + tool blocks and stored events) stays
  strictly inside .actgroup across every sampled frame with zero top-level leak.
- #31: typed #Project_N and #Chat_N references resolve owner-scoped via
  /api/refs/resolve, navigate in-app without reload, keep code fences literal,
  and treat foreign + missing ids identically (inert + 404).
- #33: ticker headlines lead with the exact same glyph & tone as their Feed row
  without consuming scrolling_headlines_chars budget.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.journey_kit import Env  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), str(detail)[:160]))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


STEPS = [
    {
        "reasoning_content": "Inspecting workspace state carefully before running a command. " * 6,
        "tool_calls": [{"name": "fs.list", "arguments": '{"path": "."}', "fragment_arguments": True}],
    },
    {"content": "Live stream finished cleanly."},
]


def seed(store, uid, main_chat):
    store.claim_greeting(uid)
    store.settings_put(uid, {
        "scrolling_headlines": True,
        "scrolling_headlines_chars": 20,
        "context_window": 128000,
    })
    now = time.time()
    # Long backlog on main_chat so scrolling up > 1 viewport is real
    for i in range(45):
        store.events_append(main_chat, "user_message", {"text": f"History prompt {i}"})
        store.events_append(main_chat, "assistant_message", {"text": f"History answer {i} " + ("detail " * 8)})

    side = store.chat_create(uid, "Release Side Chat", "side")
    proj = store.project_add(uid, "Orbital Relay", "Ship relay", now + 3600, 5, 10000)

    other_uid = store.create_user("neighbor@e.dev", "pass-123456")
    other_proj = store.project_add(other_uid, "Secret Neighbor Project", "Private", now + 3600, 5, 10000)

    # Seed typed refs message in side chat (include a user turn so it stays kind='side')
    store.events_append(side["id"], "user_message", {"text": "Show me project and chat references"})
    ref_body = (
        f"Check #Project_{proj['id']} and #Chat_{main_chat} for status. "
        f"Lookalikes: #Notathing, #Project_{other_proj['id']}, #Project_999999.\n\n"
        f"```\n#Project_{proj['id']} stays literal in code\n```"
    )
    store.events_append(side["id"], "assistant_message", {"text": ref_body})

    # Seed two unread Feed items: one topic-matched ("goal"), one hash-fallback
    f_topic = store.feed_add(uid, "post", "New goal tracking milestones ahead", "Body A")
    f_hash = store.feed_add(uid, "post", "Zephyr kernel benchmark notes today", "Body B")

    seed.main_chat = main_chat
    seed.side_chat = side["id"]
    seed.proj_id = proj["id"]
    seed.other_proj_id = other_proj["id"]
    seed.f_topic = f_topic["id"]
    seed.f_hash = f_hash["id"]


def main() -> int:
    env = Env(seed=seed, steps=STEPS, stream_delay=0.09, chunk=14).start()
    shots = ROOT / "shots" / "issues_27_30_31_33"
    shots.mkdir(parents=True, exist_ok=True)
    try:
        # API parity check for #31: foreign id and nonexistent id both return 404
        with env.session() as sess:
            r_own = sess.get(f"{env.base}/api/refs/project/{seed.proj_id}", timeout=10)
            r_foreign = sess.get(f"{env.base}/api/refs/project/{seed.other_proj_id}", timeout=10)
            r_missing = sess.get(f"{env.base}/api/refs/project/999999", timeout=10)
            check("#31 API: owned ref resolves 200; foreign and missing both return identical 404",
                  r_own.status_code == 200 and r_own.json().get("title") == "Orbital Relay"
                  and r_foreign.status_code == 404 and r_missing.status_code == 404
                  and r_foreign.json() == r_missing.json(),
                  f"own={r_own.status_code} foreign={r_foreign.status_code} missing={r_missing.status_code}")

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
            page = ctx.new_page()

            after0_hits: list[str] = []
            def _watch(route):
                if "/events?after=0" in route.request.url:
                    after0_hits.append(route.request.url)
                route.continue_()
            page.route("**/api/chats/*/events*", _watch)

            page.goto(env.base, wait_until="domcontentloaded")
            page.wait_for_selector(".bubble--agent", timeout=12000)
            page.wait_for_selector(".feed-ticker__item", timeout=10000)
            first_hits = len(after0_hits)
            check("#27 first load fetches events?after=0", first_hits >= 1, f"hits={first_hits}")

            # --- #33: Compare ticker glyphs & tones against Feed row tiles ---
            ticker_map = page.evaluate("""() => Object.fromEntries(
              [...document.querySelectorAll('.feed-ticker__item')].map(b => [
                b.dataset.feedId,
                { icon: b.dataset.icon, tone: b.dataset.tone,
                  title: b.querySelector('.feed-ticker__title')?.textContent || '',
                  hasSvg: !!b.querySelector('.feed-ticker__glyph svg') }
              ]))""")
            page.locator('[data-tab="feed"]').click()
            page.wait_for_selector(".feed-row .feed-tile", timeout=10000)
            feed_map = page.evaluate("""() => Object.fromEntries(
              [...document.querySelectorAll('.feed-row')].map(r => {
                const t = r.querySelector('.feed-tile');
                return [r.dataset.id, { icon: t?.dataset.icon, tone: t?.dataset.tone }];
              }))""")
            ft_id, fh_id = str(seed.f_topic), str(seed.f_hash)
            check("#33 ticker glyphs & tones match Feed tiles for both topic-matched and hash-fallback items",
                  ticker_map.get(ft_id, {}).get("icon") == feed_map.get(ft_id, {}).get("icon")
                  and ticker_map.get(ft_id, {}).get("tone") == feed_map.get(ft_id, {}).get("tone")
                  and ticker_map.get(fh_id, {}).get("icon") == feed_map.get(fh_id, {}).get("icon")
                  and ticker_map.get(fh_id, {}).get("tone") == feed_map.get(fh_id, {}).get("tone")
                  and ticker_map.get(ft_id, {}).get("hasSvg") is True
                  and len(ticker_map.get(ft_id, {}).get("title", "")) <= 20,
                  f"ticker={ticker_map} feed={feed_map}")
            page.screenshot(path=str(shots / "ticker_glyphs_1280_light.png"))

            # --- #27: Scroll up on Main Chat, switch away & back with NO new content -> stays on middle row, 0 after=0 ---
            page.locator('[data-tab="chat"]').click()
            page.wait_for_selector(".bubble--agent", timeout=10000)
            page.evaluate("() => { const sc = document.querySelector('.content'); sc.scrollTop = 900; }")
            page.wait_for_timeout(200)
            after0_hits.clear()
            page.locator(f'.thread[data-chat-id="{seed.side_chat}"] .thread__title').click()
            page.wait_for_selector(".entity-ref--resolved", timeout=10000)

            # --- #31: Verify typed references in side chat ---
            page.screenshot(path=str(shots / "entity_refs_1280_light.png"))
            ref_state = page.evaluate("""() => ({
              resolved: [...document.querySelectorAll('a.entity-ref--resolved')].map(a => ({
                text: a.textContent, href: a.getAttribute('href'), kind: a.dataset.refKind
              })),
              missing: [...document.querySelectorAll('.entity-ref--missing')].map(s => s.textContent),
              codeBlock: document.querySelector('pre.codeblock')?.textContent || '',
              codeLinks: document.querySelectorAll('pre.codeblock a').length,
            })""")
            check("#31 owned #Project and #Chat render clickable; foreign/missing stay inert; code fences stay literal",
                  any(r["text"] == f"#Project_{seed.proj_id}" for r in ref_state["resolved"])
                  and any(r["text"] == f"#Chat_{seed.main_chat}" for r in ref_state["resolved"])
                  and f"#Project_{seed.other_proj_id}" in ref_state["missing"]
                  and "#Project_999999" in ref_state["missing"]
                  and f"#Project_{seed.proj_id}" in ref_state["codeBlock"]
                  and ref_state["codeLinks"] == 0,
                  str(ref_state))

            # Click #Project_N -> opens Projects tab in-app with no reload and clean hash
            page.evaluate("window.__noReload = true")
            page.locator(f'a.entity-ref--resolved:has-text("#Project_{seed.proj_id}")').click()
            page.wait_for_selector(f'.list-item[data-id="{seed.proj_id}"]', timeout=10000)
            check("#31 clicking #Project_N navigates to project without reload and clears hash",
                  page.evaluate("window.__noReload === true && location.hash === ''"))

            # Return to Main Chat (no new content since we scrolled to 900) -> preserves middle scroll & ZERO after=0!
            after0_hits.clear()
            page.locator(f'.thread[data-chat-id="{seed.main_chat}"] .thread__title').click()
            page.wait_for_timeout(450)
            kept_st = page.evaluate("() => document.querySelector('.content').scrollTop")
            check("#27 revisit with no new content preserves scroll position and issues ZERO events?after=0",
                  abs(kept_st - 900) < 120 and len(after0_hits) == 0,
                  f"scrollTop={kept_st} after0={after0_hits}")

            # Switch to side chat, append a new agent reply to Main Chat while away, tap Main Chat -> lands at bottom!
            page.locator(f'.thread[data-chat-id="{seed.side_chat}"] .thread__title').click()
            page.wait_for_selector(".entity-ref--resolved", timeout=8000)
            env.store.events_append(seed.main_chat, "assistant_message", {"text": "Brand new reply at the tail!"})
            after0_hits.clear()
            page.locator(f'.thread[data-chat-id="{seed.main_chat}"] .thread__title').click()
            page.get_by_text("Brand new reply at the tail!", exact=True).wait_for(timeout=8000)
            page.wait_for_timeout(300)
            dist_bottom = page.evaluate(
                "() => { const sc = document.querySelector('.content'); return sc.scrollHeight - sc.scrollTop - sc.clientHeight; }"
            )
            check("#27 tapping a chat with new tail content lands at bottom with ZERO events?after=0",
                  dist_bottom < 60 and len(after0_hits) == 0,
                  f"dist_bottom={dist_bottom} after0={after0_hits}")

            # --- #30: Drive delayed live streaming turn & verify ZERO machinery leaks outside .actgroup ---
            leaks = []
            box = page.locator(".composer__ta")
            box.fill("Inspect workspace live.")
            box.press("Enter")
            saw_group = False
            for idx in range(25):
                snap = page.evaluate("""() => {
                  const inner = document.querySelector('.chat__inner');
                  const topLeaks = [...inner.children].filter(n =>
                    n.matches('details.think, .think--stream, .tool, .tool--stream')
                  ).map(n => n.className);
                  const grp = inner.querySelector('details.actgroup:last-of-type');
                  const done = [...inner.querySelectorAll('.bubble--agent:not(.bubble--stream)')]
                    .some(b => b.textContent.includes('Live stream finished cleanly.'));
                  return { topLeaks, hasGrp: !!grp, grpText: grp?.querySelector('.actgroup__count')?.textContent || '', done };
                }""")
                if snap["topLeaks"]:
                    leaks.append((idx, snap["topLeaks"]))
                if snap["hasGrp"] and not saw_group:
                    saw_group = True
                    page.screenshot(path=str(shots / "stream_in_actgroup_1280_light.png"))
                if snap["done"]:
                    break
                page.wait_for_timeout(150)
            check("#30 zero live machinery rows ever leaked outside .actgroup across every sampled frame",
                  saw_group and not leaks, f"saw_group={saw_group} leaks={leaks}")

            # --- Holistic chrome & overlay zero-overlap check: #conn-banner & .toasts ---
            overlap = page.evaluate("""() => {
              setConn('offline — showing saved copy');
              toast('Action toast check', { ms: 6000 });
              const ticker = document.querySelector('.feed-ticker')?.getBoundingClientRect();
              const conn = document.getElementById('conn-banner')?.getBoundingClientRect();
              const tEl = document.querySelector('.toast')?.getBoundingClientRect();
              const comp = document.querySelector('.composer')?.getBoundingClientRect();
              const intersects = (a, b) => !!(a && b && a.right > b.left && a.left < b.right && a.bottom > b.top && a.top < b.bottom);
              return {
                connInDock: !!document.querySelector('.shell-banners #conn-banner'),
                connOverTicker: intersects(conn, ticker),
                toastOverComposer: intersects(tEl, comp),
                toastOverTicker: intersects(tEl, ticker),
                connTop: conn ? Math.round(conn.top) : null,
                tickerBottom: ticker ? Math.round(ticker.bottom) : null,
                toastBottom: tEl ? Math.round(tEl.bottom) : null,
                compTop: comp ? Math.round(comp.top) : null,
              };
            }""")
            page.screenshot(path=str(shots / "chrome_no_overlap_1280_light.png"))
            page.evaluate("() => setConn('')")
            check("holistic chrome: #conn-banner never obscures .feed-ticker and .toasts never obscures .composer",
                  overlap["connInDock"] and not overlap["connOverTicker"]
                  and not overlap["toastOverComposer"] and not overlap["toastOverTicker"],
                  str(overlap))
            ctx.close()

            # 4-viewport responsive check for ticker glyphs + chat
            for label, w, h, theme in (
                ("tablet", 768, 1024, "light"),
                ("phone_portrait", 375, 812, "dark"),
                ("phone_landscape", 812, 375, "light"),
            ):
                rctx = browser.new_context(viewport={"width": w, "height": h}, service_workers="block")
                rctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
                rctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
                rpg = rctx.new_page()
                rpg.goto(env.base, wait_until="domcontentloaded")
                rpg.wait_for_selector(".feed-ticker__item", timeout=10000)
                rov = rpg.evaluate("""() => {
                  setConn('offline — showing saved copy');
                  toast('Check toast clear', { ms: 6000 });
                  const ticker = document.querySelector('.feed-ticker')?.getBoundingClientRect();
                  const conn = document.getElementById('conn-banner')?.getBoundingClientRect();
                  const tEl = document.querySelector('.toast')?.getBoundingClientRect();
                  const comp = document.querySelector('.composer')?.getBoundingClientRect();
                  const hit = (a, b) => !!(a && b && a.right > b.left && a.left < b.right && a.bottom > b.top && a.top < b.bottom);
                  return {
                    sw: document.documentElement.scrollWidth,
                    connHit: hit(conn, ticker),
                    toastHitComp: hit(tEl, comp),
                    toastHitTicker: hit(tEl, ticker),
                  };
                }""")
                check(f"responsive [{label} {w}x{h} {theme}] ticker + conn + toast zero overlap & zero overflow",
                      rov["sw"] <= w and not rov["connHit"] and not rov["toastHitComp"] and not rov["toastHitTicker"],
                      str(rov))
                rpg.screenshot(path=str(shots / f"ticker_chat_{label}_{theme}.png"))
                rctx.close()
            browser.close()
    finally:
        env.stop()

    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
