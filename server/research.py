"""Web search and page reading: the Feed's research and the assistant's
web.search / web.read tools, and a fetcher that cannot be turned against the
server's own network.

The Feed writer used to see only the user's own conversation, ideas and
goals, so its cards could only be about the user's own work ("I can file the
two issues..."). A feed that is *for* someone has to look outward at what is
new in their interests, and say where each fact came from. Two parts:

* :func:`search` (the Feed) and :func:`web_search` (the assistant's tool) go
  through ddgs, a metasearch library that runs in this process: nothing to
  install or run beside Troubadour (owner decision 2026-11-30, after a
  bundled SearXNG service). The Feed asks for this week's news first and tops a
  thin topic up with an "announced" web search, which finds release posts the
  news engines miss. An operator who runs a SearXNG-compatible endpoint can
  name it instead (``TROUBADOUR_SEARCH_URL``); that endpoint is trusted and
  may be on a private address. ``TROUBADOUR_SEARCH=off`` turns search off.
* :func:`fetch_excerpt` reads a page the search *returned*. Those URLs are
  untrusted: a result can point at ``http://169.254.169.254/`` or at the
  server's own admin port, and the fetch happens from inside the user's
  network. So it speaks only http(s), refuses any address that is not a public
  one **at connection time** (a name that resolves fine and then rebinds to a
  private address is caught after the socket connects, not just before),
  re-checks every redirect, ignores proxy variables, reads a bounded number
  of bytes of text, and hands back plain text, never markup.

Nothing here invents a fact: the writer is given each item's own excerpt and
URL, and :mod:`server.feed_posts` keeps only cards that cite one.
"""
from __future__ import annotations

import html.parser
import http.client
import io
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import warnings

from PIL import Image

from . import config

UA = "Troubadour-research/1 (self-hosted assistant)"
#: A source image's limits: the most bytes read, the most pixels decoded (a small
#: file can declare a gigapixel canvas), the least size worth showing (logos and
#: tracking pixels are not a card's picture), and the longest side kept.
IMAGE_MAX_BYTES = 5 * 1024 * 1024
IMAGE_MAX_PIXELS = 40_000_000
IMAGE_MIN_W, IMAGE_MIN_H = 300, 150
IMAGE_MAX_SIDE = 1024
#: Characters of one page's text a card may draw on.
EXCERPT_CHARS = 3000
_SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header",
         "form", "aside", "template", "iframe"}
_TEXT = {"p", "h1", "h2", "h3", "li", "blockquote", "figcaption"}


class Unsafe(Exception):
    """The address is not one this server may fetch."""


def _public(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip.split("%")[0]).is_global
    except ValueError:
        return False


def check_url(url: str) -> str:
    """Return ``url`` if it is a plain, public http(s) address, else raise
    :class:`Unsafe`. (The connection itself is checked again: see _peer_ok.)"""
    u = urllib.parse.urlsplit(str(url or ""))
    if u.scheme not in ("http", "https") or not u.hostname:
        raise Unsafe("not a plain http(s) address")
    if u.username or u.password:
        raise Unsafe("addresses with credentials are refused")
    if config.RESEARCH_ALLOW_PRIVATE:
        return url
    try:
        infos = socket.getaddrinfo(u.hostname, None)
    except OSError as exc:
        raise Unsafe(f"does not resolve: {exc}") from exc
    for info in infos:
        if not _public(info[4][0]):
            raise Unsafe("resolves to a non-public address")
    return url


def _peer_ok(sock) -> None:
    """After connecting: the peer is a public address, or the socket is closed."""
    if config.RESEARCH_ALLOW_PRIVATE:
        return
    ip = sock.getpeername()[0]
    if not _public(ip):
        sock.close()
        raise Unsafe("connected to a non-public address")


class _HTTP(http.client.HTTPConnection):
    def connect(self):
        super().connect()
        _peer_ok(self.sock)


class _HTTPS(http.client.HTTPSConnection):
    def connect(self):
        super().connect()
        _peer_ok(self.sock)


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_HTTP, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HTTPS, req, context=self._context)


class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 3

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(urllib.parse.urljoin(req.full_url, newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    # No ProxyHandler: HTTP(S)_PROXY in the environment must not route a
    # fetch around the address checks above.
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _HTTPHandler, _HTTPSHandler, _Redirects)


class _Text(html.parser.HTMLParser):
    """Title, description and readable paragraph text; nothing else."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.desc, self.parts, self.image = "", "", [], ""
        self._skip = 0
        self._in_title = False
        self._in_text = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in _SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or "").lower()
            if key in ("description", "og:description") and not self.desc:
                self.desc = (a.get("content") or "").strip()
            if key in ("og:image", "og:image:url", "twitter:image") and not self.image:
                self.image = (a.get("content") or "").strip()
        elif tag in _TEXT:
            self._in_text += 1

    def handle_endtag(self, tag):
        if tag in _SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in _TEXT and self._in_text:
            self._in_text -= 1

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_title:
            self.title += data
        elif self._in_text:
            self.parts.append(data)


def extract(markup: str, chars: int = EXCERPT_CHARS) -> dict:
    """{'title', 'text', 'image'} from a page: description first, then
    paragraphs, at most ``chars`` of it; ``image`` is the page's own og:image
    as written (maybe relative)."""
    p = _Text()
    try:
        p.feed(markup)
    except Exception:  # noqa: BLE001 - malformed markup: use what was read
        pass
    body = " ".join(" ".join(p.parts).split())
    text = " ".join(x for x in (" ".join(p.desc.split()), body) if x)
    return {"title": " ".join(p.title.split())[:200], "text": text[:chars],
            "image": p.image[:600]}


def fetch_excerpt(url: str, chars: int = EXCERPT_CHARS) -> dict | None:
    """The readable start of a public page (at most ``chars`` of its text),
    or None (refused, slow, not text)."""
    try:
        check_url(url)
        req = urllib.request.Request(url, headers={
            "User-Agent": UA, "Accept": "text/html,text/plain;q=0.8"})
        with _opener().open(req, timeout=config.RESEARCH_TIMEOUT_S) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if not ctype.startswith(("text/html", "text/plain", "application/xhtml")):
                return None
            raw = resp.read(config.RESEARCH_PAGE_MAX_KB * 1024)
            m = re.search(r"charset=([\w-]+)", ctype)
            charset = m.group(1) if m else "utf-8"
        out = extract(raw.decode(charset, errors="replace"), chars)
        img = urllib.parse.urljoin(url, out["image"]) if out["image"] else ""
        out["image"] = img if re.match(r"https?://", img) else ""
        return out if out["text"] else None
    except (Unsafe, urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        return None


def fetch_image(url: str) -> bytes | None:
    """A source page's picture as a bounded JPEG, or None.

    Fetched like a page (public addresses only, checked at connection time),
    then treated as hostile bytes: only image types, a byte cap, a pixel-count
    limit enforced by Pillow (a decompression bomb is refused, not decoded), a
    minimum size (no logos or tracking pixels), re-encoded so no metadata or
    trailing payload survives. Nothing is generated.
    """
    try:
        check_url(url)
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "image/*"})
        with _opener().open(req, timeout=config.RESEARCH_TIMEOUT_S) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower().split(";")[0].strip()
            if ctype not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
                return None
            raw = resp.read(IMAGE_MAX_BYTES + 1)
        if len(raw) > IMAGE_MAX_BYTES:
            return None
        Image.MAX_IMAGE_PIXELS = IMAGE_MAX_PIXELS
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as im:
                if im.width < IMAGE_MIN_W or im.height < IMAGE_MIN_H:
                    return None
                im = im.convert("RGB")
                if max(im.size) > IMAGE_MAX_SIDE:
                    im.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE), Image.Resampling.LANCZOS)
                out = io.BytesIO()
                im.save(out, format="JPEG", quality=85)
        return out.getvalue()
    except (Unsafe, urllib.error.URLError, http.client.HTTPException, OSError, ValueError,
            Image.DecompressionBombError, Image.DecompressionBombWarning):
        return None
    except Exception:  # noqa: BLE001 - a hostile file may raise anything in a decoder
        return None


def enabled() -> bool:
    """Can this server search the web? (the Feed writes nothing otherwise, and
    the assistant is not offered web.search)"""
    if config.SEARCH == "off":
        return False
    return bool(config.SEARCH_URL) or _ddgs() is not None


def search(query: str, limit: int = 6) -> list[dict]:
    """What is new about a Feed topic: [{title, url, snippet, published}],
    dated news first."""
    if config.SEARCH_URL:
        return _search_searxng(query, limit)
    return _feed_ddgs(query, limit)


def web_search(query: str, limit: int = 8, news: bool = False) -> list[dict]:
    """The assistant's web.search: [{title, url, snippet, published, source}].
    Raises when the search could not be made (the tool reports it)."""
    if not query.strip():
        return []
    if config.SEARCH_URL:
        return _search_searxng(query, limit)
    lib = _ddgs()
    if lib is None:
        raise RuntimeError("web search is not installed (pip install -r requirements.txt)")
    d = lib(timeout=config.RESEARCH_TIMEOUT_S)
    out: list[dict] = []
    failure = None
    empty_returns = 0
    for kind in (("news",) if news else ("text", "news")):
        # Web pages first; news after when they came back thin. Measured
        # 2026-11-30: ddgs 9.16.1 ships Bing's web engine disabled, and the
        # other web engines (Brave 429, Mojeek 403, DuckDuckGo 202, Yahoo and
        # Startpage empty) refused this server while both news engines answered.
        if kind == "news" and not news and len(
                [o for o in out if not _ENCYCLOPEDIA.match(o["url"])]) >= 3:
            break
        try:
            rows = getattr(d, kind)(query, region=config.SEARCH_REGION, max_results=limit)
        except Exception as exc:  # noqa: BLE001 - ddgs raises on "no results" too
            if "no results" not in str(exc).lower():
                failure = exc
            continue
        if not rows:
            # ddgs returns an empty list when its engines fail or are
            # throttled, which is indistinguishable from a genuine miss at
            # this layer. Keep counting these so the caller never reports a
            # transient empty as a clean "no results" answer.
            empty_returns += 1
        for r in rows or []:
            _add(out, r)
    if not out and failure is not None:
        raise failure
    if not out and empty_returns:
        raise RuntimeError(
            "search engines returned empty results (this may be a transient "
            "throttle); retry or rephrase")
    return out[:limit]


#: Encyclopedia pages ddgs puts first in every web search: real, but not what a
#: search for something current needs, so they do not count toward "enough".
_ENCYCLOPEDIA = re.compile(r"^https?://([a-z]+\.)?(wikipedia\.org|grokipedia\.com)/", re.I)


def _ddgs():
    """The ddgs class, or None when the package is missing."""
    try:
        from ddgs import DDGS
    except ImportError:
        return None
    return DDGS


#: Sponsored links a search engine mixes into its results; never a source.
_AD = re.compile(r"^https?://([^/]*\.)?(bing\.com/aclick|duckduckgo\.com/y\.js|"
                 r"googleadservices\.com/)", re.I)


def _add(out: list[dict], r: dict) -> None:
    """One ddgs row (news or text shape) as a result, unless it is an ad, not
    http(s), or already there."""
    url = str(r.get("url") or r.get("href") or "")
    if not re.match(r"https?://", url) or _AD.match(url) or any(o["url"] == url for o in out):
        return
    out.append({"title": str(r.get("title") or "")[:200], "url": url,
                "snippet": " ".join(str(r.get("body") or "").split())[:400],
                "published": str(r.get("date") or "")[:10],
                "source": str(r.get("source") or "")[:80]})


def _feed_ddgs(query: str, limit: int = 6) -> list[dict]:
    """This week's news about a topic (dated), then an "<topic> announced" web
    search (undated). Both always run: measured 2026-11-30, the second finds
    the project's own release post (godotengine.org's "Godot 4.8 RC 1") that
    ten news results for the same topic missed. [] when nothing turned up or
    the engines refused."""
    lib = _ddgs()
    if lib is None or not query.strip():
        return []
    d = lib(timeout=config.RESEARCH_TIMEOUT_S)
    out: list[dict] = []
    try:
        for r in d.news(query, region=config.SEARCH_REGION, timelimit="w", max_results=10) or []:
            _add(out, r)
    except Exception:  # noqa: BLE001 - nothing this week, or the engines refused
        pass
    news = out[:max(limit - 2, 1)]
    try:
        for r in d.text(f"{query} announced", region=config.SEARCH_REGION, timelimit="w",
                        max_results=8) or []:
            _add(news, r)
    except Exception:  # noqa: BLE001
        pass
    return news[:limit]


def _search_searxng(query: str, limit: int = 6) -> list[dict]:
    """Results from the operator's SearXNG-compatible endpoint, newest news
    first; [] when it cannot be reached."""
    base = config.SEARCH_URL
    if not base or not re.match(r"https?://", base) or not query.strip():
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for extra in ({"categories": "news", "time_range": "week"}, {"time_range": "month"}):
        params = {"q": query, "format": "json", **extra}
        try:
            with urllib.request.urlopen(  # scheme checked to http(s):// above  # nosec B310
                    f"{base}/search?{urllib.parse.urlencode(params)}",
                    timeout=config.RESEARCH_TIMEOUT_S) as resp:
                data = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", "replace"))
        except (urllib.error.URLError, OSError, ValueError):
            continue
        for r in data.get("results") or []:
            url = str((r or {}).get("url") or "")
            if not re.match(r"https?://", url) or url in seen:
                continue
            seen.add(url)
            out.append({"title": str(r.get("title") or "")[:200], "url": url,
                        "snippet": " ".join(str(r.get("content") or "").split())[:400],
                        "published": str(r.get("publishedDate") or "")[:10]})
        if out:
            break
    return out[:limit]
