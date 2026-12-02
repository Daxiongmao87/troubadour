"""A researched Feed card reads like one: dated by age, sourced, not an offer.

Expected values, written before running (the owner's reference Feed, muse.ai,
shows "14m ago", a headline stating a fact, a paragraph with the source linked
inline, and no "Let's do it" on a news item):

1. a card 14 minutes old reads "14m ago", 5 hours "5h ago", 2 days "2d ago",
   and 9 days old falls back to a date ("Nov ...")
2. a researched card shows its body link and a "Source: <site>" line, both
   opening in a new tab with rel noopener noreferrer, pointing at the stored
   source (never at anything else)
3. a researched card has NO "Let's do it"; an old "I can ..." offer is not in the Feed at all
4. a source that is not http(s) is never rendered as a link
5. at 375 px the card does not scroll sideways
6. a card whose source page had a picture shows it as a link preview: loaded,
   inside the column, opening the source in a new tab

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["TROUBADOUR_UPLOAD_ROOT"] = tempfile.mkdtemp(prefix="tbfeedui-")

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


URL = "https://example.org/ocria-nano"
PIC: dict = {}


def age(store, row_id, seconds):
    store._conn.execute("UPDATE feed_items SET created_at = ? WHERE id = ?",
                        (time.time() - seconds, row_id))
    store._conn.commit()


def seed(store, uid, chat):
    news = store.feed_add(uid, "post", "LlamaIndex ships an 8.1M-parameter OCR model that runs on CPU",
                          f"[OCRia-nano-1]({URL}) is a small OCR model distilled from a 4B model.",
                          sources=[{"title": "OCRia-nano-1", "url": URL, "published": "2026-11-28"}])
    age(store, news["id"], 14 * 60)
    offer = store.feed_add(uid, "post", "A five-hour-old post",
                           "From five hours ago.")
    age(store, offer["id"], 5 * 3600)
    store.feed_add(uid, "post", "I can file the two issues you specified",
                   "I can open them as logging work.", actionable=True)
    two_days = store.feed_add(uid, "post", "Ant Group open-sources a medical model", "MIT licensed.",
                              sources=[{"title": "x", "url": "https://other.example/x"}])
    age(store, two_days["id"], 2 * 86400)
    old = store.feed_add(uid, "post", "An older card", "from last week.")
    age(store, old["id"], 9 * 86400)
    from PIL import Image
    from server import uploads
    buf = io.BytesIO()
    Image.new("RGB", (800, 500), (40, 110, 190)).save(buf, "JPEG")
    f = uploads.save_upload(uid, "card.jpg", io.BytesIO(buf.getvalue()))
    att = store.attachment_add(uid, None, f["name"], f["mime"], f["size"], f["path"], direction="assistant")
    pic = store.feed_add(uid, "post", "A 24 KB OS runs Qwen3", "Released November 25.",
                         sources=[{"title": "llm.asm", "url": "https://example.net/llm-asm", "image": att["id"]}])
    age(store, pic["id"], 20 * 60)
    PIC["att"] = att["id"]
    # a hostile stored source must not become a link (feed_add already refuses it; this
    # pins the renderer as well by writing around the store)
    bad = store.feed_add(uid, "post", "Hostile source", "body")
    store._conn.execute("UPDATE feed_items SET sources = ? WHERE id = ?",
                        ('[{"title":"x","url":"javascript:alert(1)"}]', bad["id"]))
    store._conn.commit()


env = Env(seed=seed, steps=[{"role": "assistant", "content": "ok"}]).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, label in ((1280, "desktop"), (375, "phone")):
            ctx = browser.new_context(viewport={"width": width, "height": 900}, bypass_csp=True,
                                      service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
            page = ctx.new_page()
            page.goto(env.base, wait_until="domcontentloaded")
            page.wait_for_selector(".tab[data-tab='feed']", timeout=20000)
            page.click(".tab[data-tab='feed']")
            page.wait_for_selector(".feed-row", timeout=15000)
            page.wait_for_timeout(800)

            def row(title):
                return page.locator(f".feed-row:has(.feed-title:has-text('{title}'))")

            dates = {t: row(t).locator(".feed-date").text_content()
                     for t in ("LlamaIndex ships", "A five-hour-old", "Ant Group", "An older card")}
            if width == 1280:
                check("1. cards are dated by age, then by date",
                      dates["LlamaIndex ships"] == "14m ago" and dates["A five-hour-old"] == "5h ago"
                      and dates["Ant Group"] == "2d ago" and dates["An older card"][:3] in (
                          "Nov", "Oct", "Dec"), str(dates))
                news = row("LlamaIndex ships")
                body_link = news.locator(".feed-body a[href='%s']" % URL)
                src_link = news.locator(".feed-sources a")
                rel = src_link.first.get_attribute("rel") or ""
                check("2. a researched card links its source inline and in a Source line, safely",
                      body_link.count() == 2 and src_link.count() == 1     # inline + Source line
                      and src_link.first.get_attribute("href") == URL
                      and src_link.first.get_attribute("target") == "_blank"
                      and "noopener" in rel and "noreferrer" in rel
                      and src_link.first.text_content() == "example.org", f"rel={rel}")
                offer_rows = page.locator(".feed-row:has(.feed-title:has-text('I can file'))").count()
                check("3. a researched card has no 'Let's do it', and an old \"I can ...\" offer is not in the Feed",
                      news.locator("button:has-text(\"Let's do it\")").count() == 0 and offer_rows == 0,
                      f"offer rows={offer_rows}")
                check("4. a non-http source is never a link",
                      row("Hostile source").locator(".feed-sources, a[href^='javascript']").count() == 0)
            pic = row("A 24 KB OS runs Qwen3").locator(f"a.feed-image-link img.feed-image[src*='/attachments/{PIC['att']}/raw']")
            loaded = pic.count() == 1 and pic.evaluate("i => i.complete && i.naturalWidth > 0")
            box = pic.bounding_box() if pic.count() == 1 else None
            link = row("A 24 KB OS runs Qwen3").locator("a.feed-image-link")
            check(f"6. [{label}] a card's picture is a loaded link preview inside the column",
                  loaded and box and box["x"] >= 0 and box["x"] + box["width"] <= width + 1
                  and link.get_attribute("href") == "https://example.net/llm-asm"
                  and link.get_attribute("target") == "_blank", f"loaded={loaded} box={box}")
            sw = page.evaluate("document.documentElement.scrollWidth")
            check(f"5. [{label}] nothing scrolls sideways", sw <= width, f"scrollWidth={sw}")
            page.screenshot(path=str(Path(env.tmp) / f"feed_research_{width}.png"))
            ctx.close()
        print("shots in", env.tmp)
        browser.close()
finally:
    env.stop()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
