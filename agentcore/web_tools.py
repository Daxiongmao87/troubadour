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
SCHEMAS = [
    _fn("web.search", "Search the web. Returns numbered results: title, "
        "source and date when known, url, snippet. news=true searches news "
        "articles (dated, newest first) instead of web pages; a thin web search "
        "is topped up with news. Read a result "
        "with web.read before relying on it; cite the url you used.",
        {"query": _P, "news": {"type": "boolean"}, "max_results": _I},
        ["query"]),
    _fn("web.read", "Read a public web page as plain text. "
        "Private and local addresses are refused.",
        {"url": _P}, ["url"]),
]
NAMES = {s["function"]["name"] for s in SCHEMAS}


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
            limit = max(1, int(a.get("max_results") or 8))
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
        return True, "\n".join(lines)
    url = str(a.get("url") or "").strip()
    # The whole of what the fetcher reads (it stops at RESEARCH_PAGE_MAX_KB
    # of the page's bytes, a memory-bomb guard): no parts, no offset.
    from server import config
    page = web.fetch_excerpt(url, chars=config.RESEARCH_PAGE_MAX_KB * 1024)
    if page is None:
        return False, ("could not read that page (not public, not text, too slow, "
                       "or refused)")
    return True, f"{page.get('title') or url}\n{page.get('text') or ''}"
