"""A message sent while a turn is running steers it at the next tool round.

Expected values, written before running:

1. Script: round 1 streams text and calls a tool, round 2 does the same,
   round 3 answers "all done". The fake LLM logs every request body.
2. The user sends A, and while round 1 is still streaming sends B
   ("steer: shorter please"). Within the turn (before "all done" is on
   screen) B appears as a normal user bubble, exactly once, and no pending
   `.queued-row` is left.
3. The model request for round 2 (second logged request) carries B as a user
   message after the round-1 tool result; the round-1 request does not.
   The turn is not restarted: exactly 3 model requests are made.
4. Order: user bubble A, round-1 output, user bubble B, round-2 output,
   final answer.
5. A message sent during the final text-only round is not folded in (there is
   no next round): it runs as its own turn after "all done", as before.
6. Timings (ms, printed): keypress -> pending row, pending row -> B bubble.
7. No page errors; no horizontal overflow, at 375x812 and 1280x800 in light
   and dark.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

LOG = Path(tempfile.mkdtemp(prefix="steer-", dir=os.environ.get("TMPDIR"))) / "llm.jsonl"
os.environ["FAKE_LOG"] = str(LOG)

from journey_kit import Env  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None
STEER = "steer: shorter please"
TOOL = [{"id": "c1", "function": {"name": "shell",
                                   "arguments": json.dumps({"cmd": "echo hi"})}}]
STEPS = [
    {"role": "assistant", "content": "round one is working through the task " * 3, "tool_calls": TOOL},
    {"role": "assistant", "content": "round two is still working on it " * 2,
     "tool_calls": [dict(TOOL[0], id="c2")]},
    {"role": "assistant", "content": "all done, with a long closing summary so this final text-only round streams for a while " * 3},
    {"role": "assistant", "content": "second turn answer"},
]


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:300]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.claim_greeting(uid)


def log_requests():
    if not LOG.exists():
        return []
    return [json.loads(x) for x in LOG.read_text().splitlines() if x.strip()]


def user_texts(msgs):
    return [m["content"] for m in msgs if m.get("role") == "user" and isinstance(m.get("content"), str)]


def run_combo(browser, env, width, height, dark):
    theme = "dark" if dark else "light"
    label = f"{width}x{height} {theme}"
    LOG.write_text("")
    requests_mod = __import__("requests")
    requests_mod.post(f"http://127.0.0.1:{env.fake_port}/v1/chat/completions/reset", timeout=5)
    ctx = browser.new_context(viewport={"width": width, "height": height}, has_touch=width < 768,
                              bypass_csp=True, service_workers="block", color_scheme=theme)
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    ta = page.locator(".composer__ta")

    ta.fill("A: please do the task")
    ta.press("Enter")
    page.wait_for_selector(".bubble--stream, .bubble--agent:has-text('round one')", timeout=15000)

    t0 = time.monotonic()
    ta.fill(STEER)
    ta.press("Enter")
    page.wait_for_selector(".queued-row, .bubble--user:has-text('steer: shorter')", timeout=8000)
    t_row = (time.monotonic() - t0) * 1000
    page.wait_for_selector(".bubble--user:has-text('steer: shorter')", timeout=60000)
    t_bubble = (time.monotonic() - t0) * 1000
    done_visible = page.locator(".bubble--agent:has-text('all done')").count() > 0
    check(f"[{label}] steering message becomes a user bubble before the turn ends",
          not done_visible, f"row={t_row:.0f}ms bubble={t_bubble:.0f}ms done_visible={done_visible}")
    running = page.evaluate("""() => [...document.querySelectorAll('.actgroup')]
      .filter(g => g.dataset.actState === 'running').length""")
    check(f"[{label}] at most one activity group is still running after a steer (no orphan spinner)",
          running <= 1, running)
    print(f"TIMING [{label}] keypress->row {t_row:.0f} ms, keypress->bubble {t_bubble:.0f} ms")
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"steering-{width}-{theme}.png"))

    # 5. Send while the final text-only round is still streaming: it must not
    # be folded into that round; it runs as its own turn afterwards.
    page.wait_for_selector(".bubble--stream:has-text('all done')", timeout=90000)
    ta.fill("B2: follow-up")
    ta.press("Enter")
    page.wait_for_selector(".bubble--agent:has-text('all done')", timeout=90000)
    page.wait_for_timeout(500)
    check(f"[{label}] steering bubble appears exactly once",
          page.locator(".bubble--user:has-text('steer: shorter')").count() == 1,
          page.locator(".bubble--user:has-text('steer: shorter')").count())

    reqs = log_requests()
    first = user_texts(reqs[0]["messages"]) if reqs else []
    second = user_texts(reqs[1]["messages"]) if len(reqs) > 1 else []
    check(f"[{label}] round-1 request does not carry the steering text",
          not any(STEER in t for t in first), first[-2:])
    check(f"[{label}] round-2 request carries the steering text as a user message",
          any(STEER in t for t in second), second[-2:])
    check(f"[{label}] turn not restarted: steering added no extra request before the final round", len(reqs) >= 3 and "B2" not in json.dumps(reqs[1]["messages"]), len(reqs))
    last_roles = [m.get("role") for m in (reqs[1]["messages"] if len(reqs) > 1 else [])][-3:]
    check(f"[{label}] steering sits after the round-1 tool result", last_roles[-2:] == ["tool", "user"],
          last_roles)

    order = page.evaluate("""() => [...document.querySelectorAll('.chat__inner .bubble')]
      .map(b => (b.className.includes('--user') ? 'U:' : 'A:')
        + (b.querySelector('.b__body') || b).textContent.trim().slice(0, 20))""")
    idx = {k: next((i for i, v in enumerate(order) if k in v), -1)
           for k in ("A: please", "round one", "steer: short", "round two", "all done")}
    check(f"[{label}] order is A, round one, steer, round two, all done",
          list(idx.values()) == sorted(idx.values()) and -1 not in idx.values(), idx)

    page.wait_for_selector(".bubble--agent:has-text('second turn answer')", timeout=60000)
    check(f"[{label}] a message sent during the final round runs as its own turn",
          page.locator(".bubble--user:has-text('B2: follow-up')").count() == 1)
    check(f"[{label}] no pending row left", page.locator(".queued-row").count() == 0)
    stale = page.evaluate("""() => [...document.querySelectorAll('.actgroup')]
      .map(g => g.dataset.actState + ':' + g.textContent.trim().slice(0, 30))""")
    check(f"[{label}] no activity group left running after the turns",
          not any(x.startswith('running') for x in stale), stale)
    reqs = log_requests()
    third = user_texts(reqs[2]["messages"]) if len(reqs) > 2 else []
    check(f"[{label}] the final-round request did not carry the follow-up",
          not any("B2: follow-up" in t for t in third), third[-2:])
    check(f"[{label}] follow-up produced exactly one more model request", len(reqs) == 4, len(reqs))

    ov = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"[{label}] no horizontal overflow", ov <= 0, ov)
    check(f"[{label}] no page errors", not errors, errors[:3])
    ctx.close()


def main() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height, dark in ((1280, 800, False), (1280, 800, True),
                                    (375, 812, False), (375, 812, True)):
            env = Env(seed=seed, steps=STEPS, stream_delay=0.12, chunk=6)
            # a roomy window keeps the context summarizer from consuming scripted steps
            env.store.settings_put(env.uid, {"context_window": 131072})
            env.start()
            try:
                try:
                    run_combo(browser, env, width, height, dark)
                except Exception as e:  # keep going
                    check(f"run [{width}x{height} {'dark' if dark else 'light'}] completed",
                          False, str(e).splitlines()[0])
            finally:
                env.stop()
        browser.close()
    failed = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
