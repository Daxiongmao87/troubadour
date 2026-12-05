"""Journey J03-E24 (gh #47): an external link is a link, not a local artifact.

A reply and a card both carry ``https://example.com/workspace/index.html``
(bare, as a Markdown link with a query, and with a fragment lookalike) while
the account's sandbox really holds ``workspace/index.html``. The same reply
also names a genuine local file. Checked at 1280x800 and 375x812:

* no ``/api/files/resolve`` request carries a path cut out of a URL;
* the reply's thumbnail strip holds the genuine file only, and the card has
  no strip at all;
* clicking the external link opens it in a new browsing context (the
  ``target=_blank`` anchor), and the chat page keeps its URL, its reply and
  opens no file preview;
* the genuine file's card still opens the in-app preview.

Android's WebView hands cross-origin navigations to the system browser in
``MainActivity.shouldOverrideUrlLoading`` (``openOutside``); that is Java and
is not exercised here.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from tests.journey_kit import Env, edge, run  # noqa: E402

EXT = "https://example.com/workspace/index.html"
EXT_MD = "https://example.com/workspace/index.html?ref=workspace/notes.md"
EXT_FRAG = "https://example.com/app#/home/guest/workspace/index.html"
LOCAL_HTML = b"<!doctype html><html><body><h1>Local index</h1></body></html>"
REPORT_HTML = b"<!doctype html><html><body><h1>Genuine report</h1></body></html>"
REPLY = (
    f"The demo lives at {EXT} and the docs at [the guide]({EXT_MD}).\n\n"
    f"Deep link: {EXT_FRAG}.\n\n"
    "Your copy is at `/home/guest/workspace/report.html`."
)


def seed(store, uid, chat):
    store.claim_greeting(uid)
    ws = Path(os.environ["TROUBADOUR_SANDBOX_ROOT"]) / str(uid) / "config" / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    # The local twin of the URL's path: before gh #47 the URL surfaced it.
    (ws / "index.html").write_bytes(LOCAL_HTML)
    (ws / "notes.md").write_bytes(b"# notes\n")
    (ws / "report.html").write_bytes(REPORT_HTML)
    store.events_append(chat, "user_message", {"text": "Where is the demo?"})
    store.events_append(chat, "card", {
        "spec": {"version": 1, "title": "Demo links", "components": [
            {"type": "text", "text": f"Hosted at {EXT}"},
            {"type": "factset", "facts": [{"label": "Docs", "value": EXT_MD}]},
        ]},
        "source": EXT_FRAG,
    })
    store.events_append(chat, "assistant_message", {"text": REPLY})


def env_factory(_group: str) -> Env:
    return Env(seed=seed, steps=[{"content": "OK"}])


@edge("J03-E24", vps=("d", "m"))
def j03_e24(ctx):
    pg = ctx.page(signed_in=True)
    resolved: list[list[str]] = []
    pg.on("request", lambda r: resolved.append(json.loads(r.post_data or "{}").get("paths", []))
          if r.url.endswith("/api/files/resolve") else None)
    # The page was already loading: reload so every probe is observed.
    pg.reload(wait_until="domcontentloaded")
    pg.context.route("https://example.com/**", lambda route: route.fulfill(
        status=200, content_type="text/html",
        body="<!doctype html><title>external</title><p>external site</p>"))
    pg.wait_for_selector(".bubble--agent .file-card", timeout=15000)
    pg.wait_for_timeout(500)

    probed = sorted({p for batch in resolved for p in batch})
    cards = pg.evaluate("""() => ({
      reply: [...document.querySelectorAll('.bubble--agent .file-card__name')].map(n => n.textContent),
      cardStrips: document.querySelectorAll('.chat-card .file-strip').length,
      links: [...document.querySelectorAll('.bubble--agent a, .chat-card a')]
        .filter(a => a.href.startsWith('https://example.com/'))
        .map(a => ({ href: a.href, target: a.target, rel: a.rel })),
    })""")
    probe_ok = probed == ["/home/guest/workspace/report.html"]
    strip_ok = cards["reply"] == ["report.html"] and cards["cardStrips"] == 0
    link_ok = (len(cards["links"]) >= 5
               and all(x["target"] == "_blank" and "noopener" in x["rel"] for x in cards["links"]))

    url_before = pg.url
    link = pg.locator(f'.bubble--agent a[href="{EXT}"]').first
    with pg.context.expect_page(timeout=10000) as pop:
        link.click()
    popup = pop.value
    popup.wait_for_load_state("domcontentloaded")
    pg.wait_for_timeout(300)
    click_ok = (popup.url == EXT and pg.url == url_before
                and pg.locator(".fprev-ov").count() == 0
                and pg.locator(".bubble--agent").count() >= 1)
    popup.close()

    pg.locator(".bubble--agent .file-card").first.click()
    pg.wait_for_selector(".fprev-ov .fprev__title", timeout=8000)
    title = pg.locator(".fprev-ov .fprev__title").text_content()
    local_ok = title == "report.html"
    ctx.shot(pg)
    pg.keyboard.press("Escape")

    ok = probe_ok and strip_ok and link_ok and click_ok and local_ok and not pg.errors
    return ok, (f"probed={probed} reply={cards['reply']} cardStrips={cards['cardStrips']} "
                f"links={len(cards['links'])} popup={popup.url} click={click_ok} "
                f"local={title} errors={pg.errors[:2]}")


if __name__ == "__main__":
    sys.exit(run(env_factory, "J03-E24", only_registered=True))
