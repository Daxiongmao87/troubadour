"""Regression tests for gh #26: memory editor silently discards edits.

Mechanism pinned (web/app.js drawSettings): the MEMORY/SOUL/IDENTITY
tab handler calls `load(name)` unconditionally, replacing the textarea
value with the fetched file — unsaved typing vanishes with no prompt;
any view switch (state.view = t; draw()) rebuilds the settings view the
same way. The textarea also carries no bound label and no aria-label,
and the Save button does not name the file it saves.

Checks (red-first against 261635e):
  1. textarea has a for/id-bound label and an aria-label naming MEMORY
     (pre-fix: none -> FAIL),
  2. Save button reads "Save MEMORY" (pre-fix: "Save memory" -> FAIL),
  3. switching to SOUL while dirty opens a confirm naming MEMORY and
     defers the load; typed text still in the box (pre-fix: replaced
     silently -> FAIL),
  4. "Keep editing" cancels: modal gone, text kept, MEMORY still active,
  5. "Discard" proceeds: textarea becomes SOUL's saved text, aria and
     Save rename to SOUL,
  6. leaving Settings while dirty confirms; "Keep editing" stays,
  7. after Save, leaving prompts nothing (dirty flag cleared),
  8. cancelable beforeunload is prevented while dirty, not while clean.

gh #68 adds the ownership surface to the same tab:
  9. the tab row carries all six user-owned files and AGENTS loads
     its file,
 10. a non-persisted preamble states the read contract ("every
     conversation", "out of date") and never enters the file,
 11. the note carries an edit stamp ("edited ..."),
 12. SOUL's preamble frames it ACCESS WITH CARE.

Script-style like tests/test_menus.py: PASS/FAIL per check, TOTAL,
exit code. Needs the live server ($TB_BASE, default 127.0.0.1:8123).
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


def modal_shown(pg) -> str | None:
    card = pg.locator(".overlay .modal__card")
    if card.count() == 0:
        return None
    return card.inner_text()


def main() -> None:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": f"mem{TS}@x.io", "password": "pass-123"},
               timeout=10)
    assert r.status_code == 201, r.text
    soul = s.get(f"{BASE}/api/memory/SOUL", timeout=10).json().get("text") or ""
    cookie = s.cookies.get("tb_session")
    typed = f"dirty-{TS}"

    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(bypass_csp=True, viewport={"width": 1280, "height": 800})
        pg.goto(BASE, wait_until="domcontentloaded")
        pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'", cookie)
        pg.goto(BASE, wait_until="networkidle")
        pg.click(".sidebar__foot >> text=Settings")
        pg.wait_for_selector(".memory__ta", timeout=5000)
        pg.wait_for_function("() => typeof state.memBase === 'string'",
                             timeout=5000)

        lab = pg.evaluate("""() => {
            const ta = document.querySelector('.memory__ta');
            return { bound: !!(ta.id && document.querySelector(
                         `label[for="${ta.id}"]`)),
                     aria: ta.getAttribute('aria-label') || '' }; }""")
        check("textarea_labelled",
              lab["bound"] and "MEMORY" in lab["aria"], str(lab))
        saves = pg.evaluate("""() => [...document.querySelectorAll('button')]
            .map((x) => x.textContent).filter((t) => t === 'Save MEMORY')
            .length""")
        check("save_names_file", saves == 1, f"count={saves}")
        pg.fill(".memory__ta", typed)
        pg.click(".memory-tabs button:has-text('SOUL')")
        txt = modal_shown(pg)
        kept = pg.evaluate("() => document.querySelector('.memory__ta').value")
        check("switch_confirms",
              txt is not None and "Discard changes to MEMORY" in txt
              and kept == typed, f"modal={str(txt)[:60]!r} kept={kept!r}")
        pg.click(".overlay button:has-text('Keep editing')")
        still = pg.evaluate("""() => ({ v: document.querySelector(
            '.memory__ta').value,
            active: document.querySelector('.memory-tabs button.is-active')
                ?.textContent })""")
        check("keep_editing_preserves",
              ".overlay" not in pg.content()  # modal removed
              and still["v"] == typed and still["active"] == "MEMORY",
              str(still))

        pg.fill(".memory__ta", typed)
        pg.click(".memory-tabs button:has-text('SOUL')")
        pg.click(".overlay button:has-text('Discard')")
        try:
            pg.wait_for_function(
                "t => document.querySelector('.memory__ta').value === t",
                arg=soul, timeout=5000)
            loaded = True
        except Exception:
            loaded = False
        ren = pg.evaluate("""() => ({
            aria: document.querySelector('.memory__ta')
                .getAttribute('aria-label') || '',
            save: [...document.querySelectorAll('button')]
                .map(x => x.textContent).includes('Save SOUL') })""")
        check("discard_loads_soul",
              loaded and "SOUL" in ren["aria"] and ren["save"], str(ren))

        pg.fill(".memory__ta", typed)
        pg.click("button.tab[data-tab='chat']")
        txt = modal_shown(pg)
        check("leave_settings_confirm",
              txt is not None and "Discard changes to SOUL" in txt,
              f"modal={str(txt)[:60]!r}")
        pg.click(".overlay button:has-text('Keep editing')")
        check("keep_stays_in_settings",
              pg.locator(".memory__ta").count() == 1)

        bu = "() => { const e = new Event('beforeunload', {cancelable: true});" \
             " if (window.onbeforeunload) window.onbeforeunload(e);" \
             " return e.defaultPrevented; }"
        dirty_guard = pg.evaluate(bu)
        pg.click("button:has-text('Save SOUL')")
        pg.wait_for_selector(".toast:has-text('memory saved')", timeout=5000)
        clean_guard = pg.evaluate(bu)
        check("beforeunload_guard", dirty_guard and not clean_guard,
              f"dirty={dirty_guard} clean={clean_guard}")

        # gh #68: six persona files, tabbed. gh #67 grew the shipped
        # contract to eight user-owned files (PROACTIVE_PREFERENCES,
        # HEARTBEAT); this expectation encoded the pre-#67 six.
        tabs = pg.evaluate("""() => [...document.querySelectorAll(
            '.memory-tabs button')].map(b => b.textContent)""")
        check("eight_files_tabbed",
              tabs == ["MEMORY", "SOUL", "IDENTITY", "AGENTS", "TOOLS",
                       "USER", "PROACTIVE_PREFERENCES", "HEARTBEAT"],
              str(tabs))
        try:
            pg.click(".memory-tabs button:has-text('AGENTS')",
                     timeout=4000)
            pg.wait_for_function(
                "() => (document.querySelector('.memory__ta').value)"
                ".startsWith('# AGENTS')", timeout=5000)
            ag = True
        except Exception:
            ag = False
        check("agents_tab_loads_its_file", ag)
        pre = pg.evaluate("""() => document.querySelector(
            '.memory-note')?.textContent || ''""")
        check("preamble_states_read_contract",
              "every conversation" in pre and "out of date" in pre,
              pre[:140])
        ta_txt = pg.evaluate(
            "() => document.querySelector('.memory__ta').value")
        check("preamble_is_not_part_of_the_file",
              "every conversation" not in ta_txt, ta_txt[:60])
        stamp = pg.evaluate("""() => document.querySelector(
            '.memory-note .mem-stamp')?.textContent || ''""")
        check("edit_stamp_shown", stamp.startswith("edited"), stamp)
        pg.click(".memory-tabs button:has-text('SOUL')")
        try:
            # The beforeunload block saved `typed` INTO SOUL.md, so
            # the reload must settle on that text, not the template.
            pg.wait_for_function(
                "t => document.querySelector('.memory__ta').value === t",
                arg=typed, timeout=5000)
            care = pg.evaluate("""() => document.querySelector(
                '.memory-note')?.textContent || ''""")
        except Exception:
            care = ""
        check("soul_framed_with_care", "ACCESS WITH CARE" in care,
              care[:140])

        pg.click("button.tab[data-tab='chat']")
        check("save_clears_dirty",
              modal_shown(pg) is None
              and pg.locator(".memory__ta").count() == 0)
        b.close()

    fails = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}"
          + (f" -> {', '.join(fails)}" if fails else ""))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
