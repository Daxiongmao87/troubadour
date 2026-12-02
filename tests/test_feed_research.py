"""The Feed looks outward, cites what it found, and cannot be pointed inward.

Expected values, written before the code:

GUARD (server/research.py)
 1. refused: file://, ftp://, credentials in the URL, localhost, 127.0.0.1,
    10.x, [::1], 169.254.169.254 (cloud metadata); a public address passes
 2. a fetch of a private address is refused (the local server is never hit)
 3. a name that resolves to a PUBLIC address when checked and a PRIVATE one
    when connected (DNS rebinding) is refused after the socket connects, and
    the page is never requested
 4. a redirect to a private address is refused
 5. with the operator's explicit allow-private switch a local page reads:
    its title and paragraph text, not its script or navigation; the read is
    bounded (a 3 MB page yields a bounded excerpt); a non-text type is refused

WRITER (server/feed_posts.py)
 6. with research configured the writer is shown the items and each item's own
    excerpt, under the research prompt
 7. a card that cites an item it was shown is stored with that source,
    forced non-actionable, and keeps its link to that item
 8. a link or bare URL to anything else is removed from the text
 9. a card citing a source it was NOT shown is dropped; so is a sourceless
    informational card, and so is an offer: the Feed is researched posts only
10. the same story is not written twice: a second pass over the same results
    finds nothing new, calls no model and stores nothing new
11. a topic the user dismissed is not searched at all
12. a search endpoint that is down writes nothing, without raising
13. with search off (TROUBADOUR_SEARCH=off) nothing is searched and nothing is written

PICTURES (the source page's own og:image; nothing is generated)
14. the page's og:image is found and made absolute
15. a good image becomes a JPEG no longer than 1024 on a side; a tiny image
    (a logo or tracking pixel), a gigapixel-canvas "bomb", a non-image type,
    an oversized body and a private address are all refused
16. a sourced card gets the picture as an assistant attachment (image/jpeg) and
    the source records its id; with the per-pass cap at 0 it gets none

QUALITY (live 2026-11-30: a "GitHub Trending lists star gainers" post that
named no repository, written from a page that barely read)
17. a result whose page reads to less than RESEARCH_EXCERPT_MIN_CHARS is not
    shown to the writer, and with nothing else no model is called
18. a card that talks about its source ("the excerpt says ...") is dropped
19. the writer prompt rejects lists, trending pages, tutorials and diaries and
    demands one specific development; the world-topic prompt rejects platforms
    the person only uses for work, and asks for names unambiguous as searches
20. results with a publication date are offered before undated ones

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. Pure store +
local fake servers + a scripted writer; no network.
"""
from __future__ import annotations

import io
import json
import os
import socket
import sys
import tempfile
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["TROUBADOUR_ENV_FILE"] = ""

from agentcore import client  # noqa: E402
from server import config, feed_posts, research  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:170]}")


from PIL import Image  # noqa: E402


def _png(w, h, color=(30, 90, 200)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def _bomb():
    """A small file that declares a 20000 x 20000 canvas (400 megapixels)."""
    buf = io.BytesIO()
    Image.new("1", (20000, 20000), 0).save(buf, "PNG")
    return buf.getvalue()


HITS: dict[str, int] = {}
SEARCH_PATH = ["/article"]
SEARCHED: list[str] = []
PAGE = ("<html><head><title>OCRia nano</title><meta name=description content='An 8.1M-parameter OCR model "
        "that runs on a CPU.'></head><body><nav>NAVIGATION-MARK</nav><p>LlamaIndex released OCRia-nano-1 on "
        "November 28, 2026.</p><script>SCRIPT-MARK()</script><p>It was distilled from a 4B model.</p>"
        + "<p>The model reads printed and handwritten pages and returns text with layout boxes.</p>" * 5
        + "</body></html>")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        HITS[self.path] = HITS.get(self.path, 0) + 1
        host = f"http://127.0.0.1:{PORT}"
        if self.path.startswith("/search"):
            q = dict(p.split("=", 1) for p in self.path.split("?", 1)[1].split("&") if "=" in p)
            SEARCHED.append(urllib.request.unquote(q.get("q", "")).replace("+", " "))
            results = [{"title": "LlamaIndex ships OCRia-nano-1", "url": f"{host}{SEARCH_PATH[0]}",
                        "content": "snippet text", "publishedDate": "2026-11-28T10:00:00"}]
            if SEARCH_PATH[0] == "/article-dated":
                results = [{"title": "undated", "url": f"{host}/undated", "content": "s"},
                           {"title": "dated", "url": f"{host}/article", "content": "s",
                            "publishedDate": "2026-11-29T10:00:00"}]
            body = json.dumps({"results": results}).encode()
            ctype = "application/json"
        elif self.path in ("/thin", "/undated"):
            body = (b"<html><body><p>Top repositories today.</p></body></html>" if self.path == "/thin"
                    else PAGE.replace("OCRia-nano-1", "OCRia-undated").encode())
            ctype = "text/html"
        elif self.path == "/article":
            body, ctype = PAGE.encode(), "text/html; charset=utf-8"
        elif self.path == "/article-img":
            body, ctype = PAGE.replace("<head>", "<head><meta property='og:image' content='/img.png'>").encode(), "text/html"
        elif self.path == "/img.png":
            body, ctype = _png(900, 600), "image/png"
        elif self.path == "/tiny.png":
            body, ctype = _png(16, 16), "image/png"
        elif self.path == "/bomb.png":
            body, ctype = _bomb(), "image/png"
        elif self.path == "/huge.png":
            body, ctype = _png(900, 600) + b"\x00" * (6 * 1024 * 1024), "image/png"
        elif self.path == "/big":
            body, ctype = ("<html><body><p>" + "word " * 600000 + "</p></body></html>").encode(), "text/html"
        elif self.path == "/binary":
            body, ctype = b"%PDF-1.4 nope", "application/pdf"
        elif self.path == "/redir":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()
            return
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{PORT}"

# ---------------------------------------------------------------- GUARD
config.RESEARCH_ALLOW_PRIVATE = False
refused = []
for url in ("file:///etc/passwd", "ftp://example.org/x", "http://user:pw@example.org/", "http://localhost:8123/",
            "http://127.0.0.1/", "http://10.1.2.3/", "http://[::1]/", "http://169.254.169.254/latest"):
    try:
        research.check_url(url)
    except research.Unsafe:
        refused.append(url)
ok_public = True
try:
    research.check_url("http://93.184.216.34/")
except research.Unsafe:
    ok_public = False
check("1. non-public and non-http addresses are refused; a public one passes",
      len(refused) == 8 and ok_public, f"refused {len(refused)}/8 public={ok_public}")

HITS.clear()
check("2. a private address is refused and the server is never hit",
      research.fetch_excerpt(f"{BASE}/article") is None and "/article" not in HITS, str(HITS))

real = socket.getaddrinfo
calls = {"n": 0}


def rebinding(host, *a, **kw):
    if host == "rebind.test":
        calls["n"] += 1
        ip = "93.184.216.34" if calls["n"] == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]
    return real(host, *a, **kw)


socket.getaddrinfo = rebinding
HITS.clear()
got = research.fetch_excerpt(f"http://rebind.test:{PORT}/article")
socket.getaddrinfo = real
check("3. DNS rebinding is refused after the connect, and the page is never requested",
      got is None and calls["n"] >= 2 and "/article" not in HITS, f"resolved {calls['n']}x hits={HITS}")

import urllib.request as _ur  # noqa: E402

try:
    research._Redirects().redirect_request(_ur.Request("http://example.org/"), None, 302, "Found", {},
                                           "http://169.254.169.254/latest/meta-data/")
    redirected = True
except research.Unsafe:
    redirected = False
check("4. a redirect to a private address is refused", not redirected)

config.RESEARCH_ALLOW_PRIVATE = True
page = research.fetch_excerpt(f"{BASE}/article")
check("5a. with the operator's switch a page reads: title and paragraphs, not script or navigation",
      page and page["title"] == "OCRia nano" and "released OCRia-nano-1" in page["text"]
      and "SCRIPT-MARK" not in page["text"] and "NAVIGATION-MARK" not in page["text"], str(page)[:120])
big = research.fetch_excerpt(f"{BASE}/big")
check("5b. the read is bounded", big is not None and len(big["text"]) <= research.EXCERPT_CHARS)
check("5c. a non-text type is refused", research.fetch_excerpt(f"{BASE}/binary") is None)

# ---------------------------------------------------------------- WRITER
store = Store(os.path.join(tempfile.mkdtemp(prefix="tbfr-"), "d.db"))
uid = store.create_user("fr@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://f/v1", "api_key": "k", "model": "m", "proactive": "all"})
import time  # noqa: E402

now = time.time()
for topic in ("local llm models", "forbidden topic"):
    store.interest_state(uid, topic, now)
store.memory_write(uid, "PROACTIVE_PREFERENCES", "## Never tell me about\nforbidden topic\n")
URL1 = f"{BASE}/article"
ASKED: list[dict] = []
CARDS = [
    {"title": "LlamaIndex ships an 8.1M-parameter OCR model that runs on a CPU",
     "body": f"[OCRia-nano-1]({URL1}) is a small OCR model. More at https://evil.example/x and "
             "[another](https://evil.example/y).", "source_url": URL1, "actionable": True},
    {"title": "A made-up story", "body": "no source shown", "source_url": "https://made.up/z", "actionable": False},
    {"title": "I can file the two issues", "body": "I can open them for you.", "actionable": True},
    {"title": "Sourceless news", "body": "something happened", "actionable": False},
]


def writer(cfg, messages, tools=None, **kw):
    ASKED.append({"system": messages[0]["content"], "user": json.loads(messages[1]["content"])})
    return {"content": json.dumps(CARDS), "reasoning": None, "tool_calls": [], "usage": {}}


client.chat = writer
config.SEARCH, config.SEARCH_URL = "ddgs", BASE
feed_posts.generate(store, uid, store.settings_get(uid))
posts = [r for r in store.feed_list(uid) if r["kind"] == "post" and r["title"] != ""]
posts = [p for p in posts if p["title"] in (c["title"] for c in CARDS)]
ctx = ASKED[0]["user"]
check("6. the writer is shown the items with their own excerpts, under the research prompt",
      "ONE item from `research`" in ASKED[0]["system"] and len(ctx["research"]) == 1
      and "released OCRia-nano-1" in ctx["research"][0]["excerpt"] and ctx["research"][0]["url"] == URL1,
      str(ctx.get("research"))[:160])
sourced = [p for p in posts if p["sources"]]
check("7. a card citing a shown item is stored with that source, non-actionable",
      len(sourced) == 1 and sourced[0]["sources"][0]["url"] == URL1 and sourced[0]["actionable"] == 0
      and sourced[0]["sources"][0]["published"] == "2026-11-28", str(sourced)[:200])
body = sourced[0]["body"] if sourced else ""
check("8. links to anything but the cited item are removed",
      f"]({URL1})" in body and "evil.example" not in body and "another" in body, body[:160])
titles = {p["title"] for p in posts}
check("9. an unshown source, a sourceless news card and an offer are all dropped: the Feed is researched posts",
      "A made-up story" not in titles and "Sourceless news" not in titles
      and "I can file the two issues" not in titles and len(posts) == 1, str(titles))

before = len([r for r in store.feed_list(uid) if r["kind"] == "post"])
feed_posts.generate(store, uid, store.settings_get(uid))
after = len([r for r in store.feed_list(uid) if r["kind"] == "post"])
check("10. the same story is not written twice: a pass with nothing new calls no model and writes nothing",
      len(ASKED) == 1 and after == before, f"{before}->{after} calls={len(ASKED)}")
check("11. a dismissed topic is never searched",
      SEARCHED and all("forbidden" not in q for q in SEARCHED), str(SEARCHED))

config.SEARCH_URL = "http://127.0.0.1:9"      # nothing listens
for cached in list(store.feed_source_urls(uid)):
    pass
try:
    feed_posts.generate(store, uid, store.settings_get(uid))
    survived = True
except Exception as exc:  # noqa: BLE001
    survived = False
    print("   raised:", repr(exc))
check("12. a search endpoint that is down degrades without raising", survived)

config.SEARCH, config.SEARCH_URL = "off", BASE
SEARCHED.clear()
ASKED.clear()
feed_posts.generate(store, uid, store.settings_get(uid))
check("13. with search off nothing is searched and nothing is written (no first-person fallback)",
      not SEARCHED and not ASKED, str(len(ASKED)))
config.SEARCH = "ddgs"

# ---------------------------------------------------------------- PICTURES
config.RESEARCH_ALLOW_PRIVATE = True
page_img = research.fetch_excerpt(f"{BASE}/article-img")
check("14. the page's og:image is found and made absolute",
      page_img and page_img["image"] == f"{BASE}/img.png", str(page_img and page_img["image"]))
good = research.fetch_image(f"{BASE}/img.png")
img = Image.open(io.BytesIO(good)) if good else None
refused_all = {}
for name in ("tiny.png", "bomb.png", "huge.png", "article"):
    refused_all[name] = research.fetch_image(f"{BASE}/{name}") is None
config.RESEARCH_ALLOW_PRIVATE = False
refused_all["private"] = research.fetch_image(f"{BASE}/img.png") is None
config.RESEARCH_ALLOW_PRIVATE = True
check("15. a good image becomes a bounded JPEG; tiny, bomb, oversize, non-image and private are refused",
      img is not None and img.format == "JPEG" and max(img.size) <= 1024 and all(refused_all.values()),
      f"good={img and (img.format, img.size)} refused={refused_all}")

config.SEARCH_URL = BASE
SEARCH_PATH[0] = "/article-img"
store2 = Store(os.path.join(tempfile.mkdtemp(prefix="tbfr2-"), "d.db"))
uid2 = store2.create_user("fr2@e.dev", "pass-123")
store2.settings_put(uid2, {"base_url": "http://f/v1", "api_key": "k", "model": "m", "proactive": "all"})
store2.interest_state(uid2, "local llm models", now)
IMG_URL = f"{BASE}/article-img"
CARDS[:] = [{"title": "An OCR model that runs on CPU", "body": f"[OCRia]({IMG_URL}) is small.",
             "source_url": IMG_URL, "actionable": False}]
feed_posts.generate(store2, uid2, store2.settings_get(uid2))
row = [r for r in store2.feed_list(uid2) if r["title"] == "An OCR model that runs on CPU"]
att_id = row[0]["sources"][0].get("image") if row else None
att = store2.attachment_get(att_id) if att_id else None
check("16a. a sourced card gets the page's picture as an assistant attachment",
      att and att["mime"] == "image/jpeg" and att["direction"] == "assistant" and att["user_id"] == uid2,
      str(att)[:140])

store3 = Store(os.path.join(tempfile.mkdtemp(prefix="tbfr3-"), "d.db"))
uid3 = store3.create_user("fr3@e.dev", "pass-123")
store3.settings_put(uid3, {"base_url": "http://f/v1", "api_key": "k", "model": "m", "proactive": "all"})
store3.interest_state(uid3, "local llm models", now)
config.RESEARCH_IMAGES_MAX = 0
feed_posts.generate(store3, uid3, store3.settings_get(uid3))
row3 = [r for r in store3.feed_list(uid3) if r["title"] == "An OCR model that runs on CPU"]
check("16b. with the per-pass cap at 0 the card has no picture",
      row3 and row3[0]["sources"] and row3[0]["sources"][0].get("image") is None,
      str(row3[0]["sources"]) if row3 else "no card")

# ---------------------------------------------------------------- QUALITY
config.RESEARCH_IMAGES_MAX = 0


def fresh(tag):
    st = Store(os.path.join(tempfile.mkdtemp(prefix=f"tbfr{tag}-"), "d.db"))
    u = st.create_user(f"fr{tag}@e.dev", "pass-123")
    st.settings_put(u, {"base_url": "http://f/v1", "api_key": "k", "model": "m", "proactive": "all"})
    st.interest_state(u, "local llm models", now)
    return st, u


SEARCH_PATH[0] = "/thin"
st4, u4 = fresh(4)
ASKED.clear()
feed_posts.generate(st4, u4, st4.settings_get(u4))
check("17. a page that barely reads is not shown to the writer; nothing else, no model call",
      not ASKED and not [r for r in st4.feed_list(u4, content_only=True) if r["sources"]], f"calls={len(ASKED)}")

SEARCH_PATH[0] = "/article"
st5, u5 = fresh(5)
CARDS[:] = [{"title": "GitHub Trending spotlights daily star gainers",
             "body": f"[Top 10]({URL1}) lists repositories. The excerpt says they come from Trending.",
             "source_url": URL1},
            {"title": "OCRia-nano-1 reads handwriting on a CPU",
             "body": f"[OCRia-nano-1]({URL1}) was distilled from a 4B model.", "source_url": URL1}]
feed_posts.generate(st5, u5, st5.settings_get(u5))
t5 = [r["title"] for r in st5.feed_list(u5, content_only=True) if r["sources"]]
check("18. a card that talks about its source text is dropped; the real one is kept",
      t5 == ["OCRia-nano-1 reads handwriting on a CPU"], str(t5))

sysp = feed_posts._RESEARCH_SYSTEM
check("19. the writer demands one specific development and rejects lists, trending pages, tutorials, diaries; "
      "topics reject work platforms",
      all(w in sysp for w in ("ONE specific development", "top 10", "trending", "tutorials", "diaries"))
      and "GitHub" in feed_posts._WORLD_SYSTEM and "merely use" in feed_posts._WORLD_SYSTEM
      and "nothing else" in feed_posts._WORLD_SYSTEM)

SEARCH_PATH[0] = "/article-dated"
st6, u6 = fresh(6)
ASKED.clear()
CARDS[:] = []
feed_posts.generate(st6, u6, st6.settings_get(u6))
order = [i["title"] for i in ASKED[0]["user"]["research"]] if ASKED else []
check("20. dated results are offered before undated ones", order == ["dated", "undated"], str(order))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
srv.shutdown()
sys.exit(1 if failed else 0)
