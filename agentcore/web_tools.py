"""The assistant's web tools: web.search and web.read.

Run on the server through its research module (server/research.py: the
built-in ddgs search and the guarded page fetcher), handed in as ``web`` the
way the vault and the feed writer travel (cfg["_web"]). Offered only when the
server can search (agentcore.tools.schemas_for); read-class, no approval card.
"""


def _fn(name, desc, props=None, required=None):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props or {},
                       "required": required or []}}}


_P = {"type": "string"}
_I = {"type": "integer"}
#: web.read's part size: under the 4000 characters a tool result keeps in the
#: chat log (loop.py), so what is stored is what the model read.
_WEB_PART = 3700
#: The furthest into a page web.read goes (characters of its text).
_WEB_MAX = 60000
SCHEMAS = [
    _fn("web.search", "Search the web. Returns numbered results: title, "
        "source and date when known, url, snippet. news=true searches news "
        "articles (dated, newest first) instead of web pages; a thin web search "
        "is topped up with news. Read a result "
        "with web.read before relying on it; cite the url you used.",
        {"query": _P, "news": {"type": "boolean"}, "max_results": _I},
        ["query"]),
    _fn("web.read", "Read a public web page as plain text, in parts of "
        f"{_WEB_PART} characters; offset=<next_offset> reads the next part. "
        "Private and local addresses are refused.",
        {"url": _P, "offset": _I}, ["url"]),
]
NAMES = {s["function"]["name"] for s in SCHEMAS}
#: Mirrors agentcore.tools._OUTPUT_CAP (what a tool result keeps).
_OUTPUT_CAP = 4000


def execute(name, a, web):
    """Run web.search / web.read through ``web`` (server/research.py, or None
    when this server cannot search); returns (ok, output-text)."""
    if web is None:
        return False, "web search is off on this server"
    if name == "web.search":
        query = str(a.get("query") or "").strip()
        if not query:
            return False, "give a query"
        try:
            limit = max(1, min(int(a.get("max_results") or 8), 15))
        except (TypeError, ValueError):
            limit = 8
        try:
            rows = web.web_search(query, limit=limit, news=bool(a.get("news")))
        except Exception as exc:  # noqa: BLE001 - engines refused, network down
            return False, f"search failed: {str(exc)[:200]}"
        if not rows:
            return True, f"no results for {query!r}"
        lines = []
        for i, r in enumerate(rows, 1):
            meta = " · ".join(x for x in (r.get("source"), r.get("published")) if x)
            lines.append(f"{i}. {r['title']}" + (f" ({meta})" if meta else "")
                         + f"\n   {r['url']}" + (f"\n   {r['snippet']}" if r.get("snippet") else ""))
        return True, "\n".join(lines)[:_OUTPUT_CAP]
    url = str(a.get("url") or "").strip()
    try:
        offset = max(0, int(a.get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0
    if offset >= _WEB_MAX:
        return False, f"web.read stops at {_WEB_MAX} characters of a page"
    page = web.fetch_excerpt(url, chars=min(offset + _WEB_PART + 1, _WEB_MAX))
    if page is None:
        return False, ("could not read that page (not public, not text, too slow, "
                       "or refused)")
    text = page.get("text") or ""
    part = text[offset:offset + _WEB_PART]
    if not part:
        return True, f"{page.get('title') or url}: nothing more after offset {offset}"
    more = len(text) > offset + _WEB_PART and offset + _WEB_PART < _WEB_MAX
    tail = (f"\n[next_offset={offset + _WEB_PART}]" if more else "\n[end of page]")
    head = f"{page.get('title') or url}\n" if offset == 0 else ""
    return True, head + part + tail
