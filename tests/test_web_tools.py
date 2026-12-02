"""Built-in web search (ddgs): the Feed's research and the assistant's web tools.

Expected values, written before running:

RESEARCH (server/research.py)
 1. a ddgs row maps to {title, url, snippet, published (YYYY-MM-DD), source} for
    both shapes (news: url/date/source, text: href); ads (bing.com/aclick,
    duckduckgo.com/y.js), non-http links and repeats are dropped
 2. the Feed search runs BOTH queries: this week's news (dated) and
    "<topic> announced" (undated); with 10 news results it keeps limit-2 of them
    and adds the announcement; news failing leaves the announcement; both
    failing is [] without raising
 3. web_search(news=True) asks news; otherwise web pages, topped up with news
    when fewer than three are real pages (encyclopedias do not count: ddgs
    9.16.1 ships Bing's web engine disabled and the other web engines refused
    this server); nothing anywhere is []; a refusal with no news raises
 4. TROUBADOUR_SEARCH=off: enabled() is False; on with ddgs installed: True; an
    operator's TROUBADOUR_SEARCH_URL is searched instead of ddgs
 5. the Feed offers per topic at most two dated results and one undated

TOOLS (agentcore/tools.py)
 6. web.search and web.read are offered only when cfg["_web"] is set, and are
    read-class (no approval card)
 7. web.search lists numbered results with source, date, url and snippet; an
    empty result says so; a failed search is ok=False with the reason
 8. web.read returns the title and the first part with next_offset; the next
    offset continues; past the end says so; an unreadable page is ok=False
 9. web.read refuses a private address (the real guarded fetcher)
10. the system prompt names web.search only when the tools are offered
11. every system prompt asks for perseverance and other routes (the desktop
    browser among them) and keeps a user's denial as their answer

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. A fake ddgs; no
network.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["TROUBADOUR_ENV_FILE"] = ""
from agentcore import prompts, tools  # noqa: E402
from server import config, feed_posts, research  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


CALLS: list[tuple] = []
PLAN = {"news": None, "text": None}


class FakeDDGS:
    def __init__(self, timeout=None, **kw):
        self.timeout = timeout

    def _do(self, kind, q, kw):
        CALLS.append((kind, q, kw))
        p = PLAN[kind]
        if isinstance(p, Exception):
            raise p
        return p or []

    def news(self, q, **kw):
        return self._do("news", q, kw)

    def text(self, q, **kw):
        return self._do("text", q, kw)


research._ddgs = lambda: FakeDDGS
config.SEARCH, config.SEARCH_URL, config.SEARCH_REGION = "ddgs", "", "uk-en"


def news_row(i):
    return {"date": f"2026-11-2{i % 10}T10:00:00+00:00", "title": f"News {i}",
            "body": f"body {i}", "url": f"https://n.example/{i}", "source": "Paper"}


# 1
out: list[dict] = []
research._add(out, news_row(1))
research._add(out, {"title": "Page", "href": "https://p.example/a", "body": "  b  c "})
for bad in ("https://www.bing.com/aclick?ld=x", "https://duckduckgo.com/y.js?ad=1",
            "javascript:alert(1)", "https://n.example/1"):
    research._add(out, {"title": "x", "href": bad})
check("1. rows map from both shapes; ads, non-http and repeats are dropped",
      len(out) == 2 and out[0] == {"title": "News 1", "url": "https://n.example/1", "snippet": "body 1",
                                   "published": "2026-11-21", "source": "Paper"}
      and out[1]["url"] == "https://p.example/a" and out[1]["published"] == "" and out[1]["snippet"] == "b c",
      out)

# 2
PLAN["news"] = [news_row(i) for i in range(10)]
PLAN["text"] = [{"title": "Godot 4.8 RC 1", "href": "https://godotengine.org/article/rc1", "body": "rc"}]
CALLS.clear()
got = research.search("Godot Engine", limit=6)
kinds = [(k, q, kw.get("timelimit"), kw.get("region")) for k, q, kw in CALLS]
check("2a. the Feed runs news and 'announced' (this week, the region); keeps limit-2 news + the announcement",
      kinds == [("news", "Godot Engine", "w", "uk-en"), ("text", "Godot Engine announced", "w", "uk-en")]
      and len(got) == 5 and got[-1]["url"] == "https://godotengine.org/article/rc1"
      and all(g["published"] for g in got[:4]), f"{kinds} n={len(got)}")
PLAN["news"] = RuntimeError("No results found.")
got = research.search("Godot Engine", limit=6)
check("2b. news failing still leaves the announcement", [g["url"] for g in got] == ["https://godotengine.org/article/rc1"])
PLAN["text"] = RuntimeError("blocked")
try:
    got = research.search("Godot Engine", limit=6); raised = False
except Exception:  # noqa: BLE001
    raised = True
check("2c. both failing is [] without raising", not raised and got == [])

# 3
pages = [{"title": f"T{i}", "href": f"https://t.example/{i}"} for i in range(3)]
PLAN["news"], PLAN["text"] = [news_row(3)], pages
CALLS.clear()
n = research.web_search("mcp", limit=5, news=True)
t = research.web_search("mcp", limit=5)
check("3a. news=True asks news only; a web search with three real pages asks nothing more; the region",
      [c[0] for c in CALLS] == ["news", "text"] and CALLS[0][2].get("region") == "uk-en"
      and n[0]["url"] == "https://n.example/3" and [x["url"] for x in t] == [p["href"] for p in pages], CALLS)
PLAN["text"] = [{"title": "Wiki", "href": "https://en.wikipedia.org/wiki/MCP"},
                {"title": "Grok", "href": "https://grokipedia.com/page/MCP"}]
CALLS.clear()
thin = research.web_search("mcp", limit=5)
check("3b. a thin web search (encyclopedias only) is topped up with news",
      [c[0] for c in CALLS] == ["text", "news"]
      and [x["url"] for x in thin] == ["https://en.wikipedia.org/wiki/MCP", "https://grokipedia.com/page/MCP",
                                       "https://n.example/3"], [x["url"] for x in thin])
PLAN["text"] = RuntimeError("No results found.")
PLAN["news"] = RuntimeError("No results found.")
empty = research.web_search("nothing here")
PLAN["text"] = RuntimeError("HTTP 403 blocked")
try:
    research.web_search("blocked"); raised = ""
except Exception as exc:  # noqa: BLE001
    raised = str(exc)
PLAN["news"] = [news_row(4)]
rescued = research.web_search("blocked")
check("3c. nothing anywhere is []; web refused with no news raises; web refused but news answering is news",
      empty == [] and "403" in raised and [x["url"] for x in rescued] == ["https://n.example/4"], raised)

# 4
config.SEARCH = "off"
off = research.enabled()
config.SEARCH = "ddgs"
on = research.enabled()
seen = []
orig = research._search_searxng
research._search_searxng = lambda q, limit=6: seen.append(q) or [{"title": "s", "url": "https://s.example/",
                                                                   "snippet": "", "published": ""}]
config.SEARCH_URL = "http://my-searx:8888"
via = research.search("topic")
research._search_searxng = orig
config.SEARCH_URL = ""
check("4. off is off; ddgs is on by default; an operator's SEARCH_URL is searched instead",
      off is False and on is True and seen == ["topic"] and via[0]["url"] == "https://s.example/")

# 5
research.search = lambda q, limit=6: (
    [{"title": f"d{i}", "url": f"https://d.example/{i}", "snippet": "", "published": "2026-11-29"} for i in range(4)]
    + [{"title": f"u{i}", "url": f"https://u.example/{i}", "snippet": "", "published": ""} for i in range(3)])
research.fetch_excerpt = lambda u, chars=research.EXCERPT_CHARS: {"title": "t", "text": "x" * 600, "image": ""}


class _Store:
    def feed_source_urls(self, uid):
        return set()


items = feed_posts.gather_research(_Store(), 1, ["topic"], [])
check("5. per topic: two dated results and one undated",
      [i["title"] for i in items] == ["d0", "d1", "u0"], [i["title"] for i in items])

# 6
names_off = {s["function"]["name"] for s in tools.schemas_for({})}
names_on = {s["function"]["name"] for s in tools.schemas_for({"_web": research})}
check("6. the web tools are offered only with search, and are read-class",
      "web.search" not in names_off and "web.read" not in names_off
      and {"web.search", "web.read"} <= names_on
      and tools.TOOL_CLASS["web.search"] == tools.TOOL_CLASS["web.read"] == "read")


class FakeWeb:
    rows: list = []
    err: Exception | None = None
    page: dict | None = None

    def web_search(self, q, limit=8, news=False):
        self.last = (q, limit, news)
        if self.err:
            raise self.err
        return self.rows

    def fetch_excerpt(self, url, chars=3000):
        self.asked = chars
        if self.page is None:
            return None
        return dict(self.page, text=self.page["text"][:chars])


def run(name, args, web):
    return tools.execute(1, name, args, None, None, {"_web": web}, 1)


# 7
w = FakeWeb()
w.rows = [{"title": "MCP goes stateless", "url": "https://i.example/mcp", "snippet": "The spec changed.",
           "published": "2026-11-24", "source": "InfoWorld"}]
ok, text = run("web.search", {"query": "mcp", "news": True, "max_results": 99}, w)
check("7a. results are numbered with source, date, url and snippet; max_results is bounded",
      ok and text.startswith("1. MCP goes stateless (InfoWorld · 2026-11-24)\n   https://i.example/mcp\n   The spec")
      and w.last == ("mcp", 15, True), text[:120])
w.rows = []
ok2, text2 = run("web.search", {"query": "zzz"}, w)
w.err = RuntimeError("engines refused")
ok3, text3 = run("web.search", {"query": "zzz"}, w)
ok4, text4 = run("web.search", {"query": "x"}, None)
check("7b. no results says so; a failure is ok=False with the reason; search off says so",
      ok2 and "no results" in text2 and not ok3 and "engines refused" in text3
      and not ok4 and "off" in text4, f"{text2} | {text3} | {text4}")

# 8
w = FakeWeb()
w.page = {"title": "Godot 4.8 RC 1", "text": "A" * 3700 + "B" * 3700 + "C" * 100, "image": ""}
ok, p1 = run("web.read", {"url": "https://godotengine.org/a"}, w)
ok2, p2 = run("web.read", {"url": "https://godotengine.org/a", "offset": 3700}, w)
ok3, p3 = run("web.read", {"url": "https://godotengine.org/a", "offset": 7400}, w)
ok4, p4 = run("web.read", {"url": "https://godotengine.org/a", "offset": 9000}, w)
w.page = None
ok5, p5 = run("web.read", {"url": "https://gone.example/"}, w)
check("8. web.read pages through a page: title, parts, next_offset, end, unreadable",
      ok and p1.startswith("Godot 4.8 RC 1\nAAA") and p1.endswith("[next_offset=3700]") and len(p1) <= 4000
      and ok2 and p2.startswith("BBB") and p2.endswith("[next_offset=7400]")
      and ok3 and p3.startswith("CCC") and p3.endswith("[end of page]")
      and ok4 and "nothing more" in p4 and not ok5 and "could not read" in p5,
      f"{p1[-25:]} | {p2[-25:]} | {p3[-20:]} | {p4[:40]}")

# 9
real = __import__("importlib").reload(research)
real._ddgs = lambda: FakeDDGS
ok, out9 = run("web.read", {"url": "http://127.0.0.1:1/admin"}, real)
check("9. web.read refuses a private address", not ok and "could not read" in out9, out9)


# 10
class _PS:
    def memory_read(self, uid, name):
        return ""

    def settings_get(self, uid):
        return {}

    def __getattr__(self, name):          # every other read: nothing stored
        return lambda *a, **k: []


with_web = prompts.system(1, _PS(), web=True)
without = prompts.system(1, _PS())
check("10. the prompt names web.search only when the tools are offered",
      "web.search" in with_web and "web.search" not in without)
check("11. every prompt asks for perseverance, other routes (the desktop browser among them), "
      "and keeps a denial as the user's answer",
      all("Persevere." in p and "desktop browser" in p and "denied is their answer" in p
          for p in (with_web, without)))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
