"""gh #31 regression: tool cards must not silently hard-truncate.

Mechanism pinned (web/app.js renderEvent tool branch):
  1. Long tool_result output (>600 chars) keeps a preview BUT gains a
     details/"… show more" control; expanded text equals the FULL
     payload (pre-fix: String(p.output).slice(0, 600) — the rest was
     unreachable even though the events API returns full payloads).
  2. Long tool_call args expand to pretty-printed JSON (2-space).
  3. The head carries the payload size ("· 4.2 KB" pattern).
  4. Negative control: a SHORT output/args card has NO details
     element at all — the expand control means truncation happened,
     it must not appear vacuously.
Runs renderEvent directly in the live page (throwaway account).
"""
import os
import time

import requests
from playwright.sync_api import sync_playwright

from _tbbase import base  # noqa: E402
BASE = base()
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail}]" if detail else ""))


LONG = "".join(f"line{i} abcdefghij\n" for i in range(150))  # ~2100 chars


def render(page, ev):
    return page.evaluate(
        "(ev) => { const n = renderEvent(ev); return {"
        " html: n.outerHTML, text: n.textContent,"
        " preview: (n.querySelector('.tool__body') || {})"
        "   .textContent || null,"
        " hasDetails: !!n.querySelector('details'),"
        " summary: (n.querySelector('summary')||{}).textContent || null,"
        " detailsText: (() => { const d = n.querySelector('details');"
        "   if (!d) return null; d.open = true;"
        "   return d.textContent.replace((d.querySelector('summary')"
        "     || {}).textContent || '', ''); })()"
        " }; }", ev)

def main():
    ts = int(time.time())
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": f"tk31{ts}@x.io", "password": "pass-123"},
               timeout=10)
    assert r.status_code == 201, r.text
    cookie = s.cookies.get("tb_session")
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(bypass_csp=True, viewport={"width": 1280, "height": 800})
        pg.goto(BASE, wait_until="domcontentloaded")
        pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'", cookie)
        pg.goto(BASE, wait_until="networkidle")

        long_res = render(pg, {"type": "tool_result", "created_at": 1,
                               "payload": {"ok": True, "output": LONG}})
        check("long output: expand control exists", long_res["hasDetails"],
              long_res["html"][:80])
        check("long output: summary says show more",
              bool(long_res["summary"]) and "show more" in
              long_res["summary"].lower(), f"summary={long_res['summary']!r}")
        expanded = long_res["detailsText"] or ""
        check("long output: expansion holds FULL payload",
              expanded.strip() == LONG.strip(),
              f"len={len(expanded)} want={len(LONG)}")
        check("long output: head carries size", "KB" in long_res["text"],
              long_res["text"][:40])
        check("long output: preview is a prefix of the payload",
              LONG.startswith((long_res["preview"] or "")[:200]))

        short_res = render(pg, {"type": "tool_result", "created_at": 1,
                                "payload": {"ok": True, "output": "done\n"}})
        check("negative control: short output has NO expand control",
              not short_res["hasDetails"])

        args = {"path": "/x", "text": "y" * 800, "n": 3}
        long_call = render(pg, {"type": "tool_call", "created_at": 1,
                                "payload": {"name": "fs.write", "args": args}})
        check("long args: expand control exists", long_call["hasDetails"])
        pretty = long_call["detailsText"] or ""
        check("long args: expansion is pretty-printed JSON",
              '\n  "path"' in pretty or '\n  "text"' in pretty,
              pretty[:60])

        short_call = render(pg, {"type": "tool_call", "created_at": 1,
                                 "payload": {"name": "ls", "args": {}}})
        check("negative control: short args have NO expand control",
              not short_call["hasDetails"])
        b.close()

    print(f"TOTAL {sum(results)}/{len(results)}")
    raise SystemExit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
