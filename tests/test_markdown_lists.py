"""Regression: renderMarkdown must terminate on list-bearing text (hang).

Mechanism pinned (2026-11-14, node receipt: the 6-char "- a" never
returned; chat-13 bubble 7 OOMed the heap ~50 s):

  1. indentOf() counted EVERY space in a line (when no tab is present
     its fallback kept the whole line), so "- a" claimed indent 1.
  2. renderList sliced at that indent - landing AFTER the marker - its
     anchored match failed, and it returned WITHOUT advancing i.
  3. renderMarkdown looped on the same index forever, appending a fresh
     empty <ul> per pass: the boot main thread froze (user: spinner
     forever) and the heap grew until OOM.
  Sibling path: isListItem()'s /^[-*]|\\d+\\./ alternation is unanchored
  on its second branch, so any deeper prose line containing "2." was
  claimed as a nested item - the same non-advancing recursion.

Harness mechanics (both learned the hard way this session): the render
runs in a WEB WORKER, because playwright's wait_for_function enforces
its timeout in the page - a blocked main thread defeats the predicate
AND the timer, and the first two versions of this harness died exactly
that way. Termination is judged by a python-side wall clock polling
window.__done (main thread stays free while the worker spins), and each
shape gets its own browser, closed in finally, so a spinning worker
dies with the process. The page is served from a routed https origin:
blob: Workers are refused on opaque origins. plain_no_list is the
negative control: it must PASS even on the broken build, proving the
harness can pass at all.

Script-style like the other tests/: PASS/FAIL per check, exit non-zero
on any FAIL. No server needed - markdown.js is loaded from disk.
"""
from __future__ import annotations

import time
from pathlib import Path

from playwright.sync_api import sync_playwright

MD_SRC = (Path(__file__).resolve().parent.parent
          / "web" / "markdown.js").read_text()
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:200]}", flush=True)


# Worker-side DOM stub + tree walker: renderMarkdown only ever calls
# createElement/createTextNode/createDocumentFragment/appendChild.
# tagName is uppercased like the real DOM contract.
STUB = """
function mk(tag) { return { tagName: tag.toUpperCase(), className: '', style: {},
  textContent: '', children: [],
  appendChild(c) { this.children.push(c); return c; },
  append(...cs) { for (const c of cs) this.children.push(c); },
  insertBefore(c) { this.children.unshift(c); return c; },
  setAttribute(k, v) { this[k] = v; }, addEventListener() {},
  get childNodes() { return this.children; },
  get firstChild() { return this.children[0] || null; } }; }
self.document = { createElement: mk,
  createTextNode: (t) => ({ nodeType: 3, textContent: t }),
  createDocumentFragment: () => mk('#fragment'), body: mk('body') };
self.navigator = {};
function walk(n, tags, texts) {
  for (const c of (n.children || [])) {
    if (c.nodeType === 3) { texts.push(String(c.textContent)); continue; }
    tags.push(c.tagName);
    if (c.children.length) walk(c, tags, texts);
    else texts.push(String(c.textContent || ''));
  }
}
"""

RUNNER = """([stub, src, text]) => {
  window.__done = false; window.__res = null;
  const code = stub + '\\n' + src + '\\n' +
    'self.onmessage = (e) => { try { const f = renderMarkdown(e.data);' +
    ' const tags = []; const texts = []; walk(f, tags, texts);' +
    " self.postMessage({ err: '', tags: tags.join(',')," +
    ' text: texts.join("").slice(0, 400) }); }' +
    ' catch (err) { self.postMessage({ err: String(err),' +
    ' tags: "", text: "" }); } };';
  const w = new Worker(
    URL.createObjectURL(new Blob([code], { type: 'text/javascript' })));
  w.onmessage = (e) => { window.__res = e.data; window.__done = true; };
  w.postMessage(text);
  window.__w = w;
}"""

SHAPES = {
    # The exact killer: bullet text containing a space after "- a".
    "bullet_with_words": "- alpha beta gamma",
    # Chat-13 bubble 7's real shape: bold, backticks, em-dash words.
    "real_intro_shape": (
        "Quick orientation for this box:\n\n"
        "- **Workspace**: `/home/guest/workspace` — read write run\n"
        "- **Browser**: navigate click screenshot pages\n\n"
        "1. Build or fix something (scripts web pages)\n"
        "2. Research something and summarize it\n"),
    "nested_and_tab": "top text\n- outer item text\n  - nested item text\n"
                      "\t- tabbed item text\n",
    # isListItem's unanchored branch: "2." anywhere claimed the line as
    # a nested item - the same non-advancing recursion. Note: renderList
    # DROPS deeper prose lines inside a list (pre-existing behavior, not
    # the hang); this pins single-UL structure and bullet siblings only.
    "nested_prose_decimal": "- one thing\n  see item 2. for details\n"
                            "- two thing\n",
    "plain_no_list": "just a sentence with spaces and, commas, here",
}


def render_shape(page, text: str) -> dict | None:
    """Render in a worker; return its reply, or None if it never came."""
    page.evaluate(RUNNER, [STUB, MD_SRC, text])
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if page.evaluate("window.__done === true"):
            return page.evaluate("window.__res")
        time.sleep(0.1)
    return None


def main() -> None:
    with sync_playwright() as p:
        for name, text in SHAPES.items():
            browser = p.chromium.launch()
            try:
                page = browser.new_page(bypass_csp=True, service_workers="block")
                page.route("**/*", lambda r: r.fulfill(
                    status=200, content_type="text/html",
                    body="<title>md</title>"))
                page.goto("https://md.test/")
                r = render_shape(page, text)
                if r is None:
                    check(f"terminates: {name}", False,
                          "worker never replied (infinite loop)")
                    continue
                check(f"terminates: {name}", not r["err"], r["err"])
                if name == "bullet_with_words":
                    check("bullet_content_kept",
                          "alpha beta gamma" in r["text"],
                          repr(r["text"][:80]))
                    check("bullet_is_list",
                          "UL" in r["tags"] and "LI" in r["tags"],
                          r["tags"][:80])
                if name == "nested_and_tab":
                    check("nested_list_rendered",
                          r["tags"].count("UL") >= 2, r["tags"][:120])
                if name == "nested_prose_decimal":
                    check("decimal_prose_not_a_list",
                          "one thing" in r["text"]
                          and "two thing" in r["text"]
                          and r["tags"].count("UL") == 1
                          and "OL" not in r["tags"],
                          r["tags"][:120])
                if name == "real_intro_shape":
                    check("ordered_and_bold",
                          "OL" in r["tags"] and "STRONG" in r["tags"]
                          and "CODE" in r["tags"], r["tags"][:120])
                if name == "plain_no_list":
                    check("plain_text_passthrough",
                          "just a sentence" in r["text"],
                          repr(r["text"][:80]))
            except Exception as e:
                check(f"terminates: {name}", False,
                      "harness: " + str(e)[:160])
            finally:
                browser.close()

    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed", flush=True)
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
