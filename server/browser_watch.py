"""Read a watch page with the account sandbox's Chromium."""
from html.parser import HTMLParser
import re
import shlex
from urllib.parse import urlsplit


def evidence_url(candidate, messages):
    """Accept a public HTTPS page URL quoted verbatim in the chat evidence."""
    if not isinstance(candidate, str) or len(candidate) > 1000:
        return ""
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?:/[^\s<>]*)?", candidate):
        return ""
    host = urlsplit(candidate).hostname
    if not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}", host or ""):
        return ""
    if host.endswith((".localhost", ".local", ".internal", ".test")):
        return ""
    for message in messages:
        links = re.findall(r'https://[^\s<>"\x27]+', message["text"])
        if candidate in (link.rstrip(").,;!?]") for link in links):
            return candidate
    return ""


class _PageText(HTMLParser):
    """Keep visible document text while dropping scripts and document chrome."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"head", "script", "style", "noscript", "nav", "footer", "svg"}:
            self.hidden.append(tag)

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def snapshot(manager, user_id, url):
    """Render a page in a temporary Chromium profile and return bounded text."""
    if manager.get_takeover(user_id):
        return ""
    manager.ensure(user_id)
    result = manager.run(
        user_id,
        'profile=$(mktemp -d) || exit 1; trap \'rm -rf "$profile"\' EXIT; '
        'timeout -k 2s 20s chromium --headless --no-sandbox --disable-gpu '
        '--disable-background-networking --no-first-run --disable-extensions '
        '--disable-sync --user-data-dir="$profile" --dump-dom '
        f'{shlex.quote(url)}',
        timeout=25,
    )
    if result.get("rc") != 0 or not isinstance(result.get("out"), str):
        return ""
    dom = result["out"]
    if "chrome-error://" in dom or 'id="main-frame-error"' in dom:
        return ""
    page = _PageText()
    page.feed(dom[:600_000])
    return " ".join(" ".join(page.parts).split())[:12_000]
