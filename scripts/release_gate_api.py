#!/usr/bin/env python3
"""release_gate_api.py - the half of the release CI gate that talks to GitHub.

`release_ci_gate.py` decides whether a commit may be published; this module is
only how it asks, and what an answer is allowed to mean. It is split out because
the rule (which states block, which are waived, what the log says) and the
reading (paging, rate limits, the API root the runner's token may be sent to)
are two different jobs, and CONTRIBUTING keeps files under 1000 lines.

Two rules live here and nowhere else:

* **A read that did not answer is never "no failures".** Every failure becomes an
  `ApiError` carrying the status and, when GitHub asked for one, how long to wait
  (`throttle_wait` reads the headers, not the status: GitHub answers a rate limit
  with 403 as often as with 429). The deciding module turns that into a refusal
  that says what to do next.
* **The token goes where the operator means it to.** The API root is an input
  (`--api-base`, `$GITHUB_API_URL`) and this is the only request the runner makes
  that carries a credential, so `api_root_problem` checks it before the token is
  attached and `CheckedRedirects` checks every hop again - https, or plain http to
  a loopback host for a test stand-in, and never a hop to a different host than
  the root the token was checked for. The opener also carries no `ProxyHandler`
  from the environment, as `server/research.py` does: an `HTTP(S)_PROXY` in the
  environment would route the credential to a peer no destination check ever saw.
  Same rule as `server/research.py` and SECURITY.md apply to a base the app fetches.

Everything that comes back is also collapsed to one line (`clean`, `excerpt`)
before it can reach a log line, an Actions annotation or the job summary, none of
which read their input the way a terminal does.

Standard library only, like the rest of scripts/.
"""
from __future__ import annotations

import http.client
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

# Hosts that may be reached over plain http: the tests' stand-in API and a local
# proxy. Everywhere else the API root must speak https before a token goes to it.
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "[::1]", "localhost"}
# Transport bounds, not work bounds: one hung HTTPS request must not hold the
# release job open, and every failed read is retried until the deadline below.
# The limit ledger (docs/generation-caps.md) carries this constant, the page size
# of paged() and the API error excerpt, each with the evidence behind it.
REQUEST_TIMEOUT_S = 30
# The largest page GitHub's list endpoints answer with; paged() keeps asking for
# pages until one comes back short, so the whole history is still reached.
PAGE_SIZE = 100
# An API error body quoted into one log line: GitHub's error JSON leads with
# `{"message": ...}`, and the excerpt also lands in the job summary.
ERROR_BODY_CHARS = 200


# A status GitHub only ever answers when it is turning the request away because of
# how often it is being asked. GitHub says a primary rate limit is answered with
# `403 or 429` (and `x-ratelimit-remaining: 0`) and a secondary one with `403 or
# 429` (and usually `retry-after`), so 403 belongs here and not in PERMANENT_STATUS:
# treating every 403 as a permissions bug turns a busy API into a refused release
# that sends the operator to fix a token that was fine.
RATE_LIMIT_STATUS = (403, 429)
# A read that waiting cannot fix: a token without the permission, a repository or
# commit that is not there, a request GitHub refuses outright. These refuse at once
# instead of holding the release job until the wait runs out.
PERMANENT_STATUS = (401, 404, 422)
# What each permanent answer actually says, so a refusal sends whoever is releasing
# to fix the thing that is wrong. Every one of PERMANENT_STATUS reaches the
# permissions hint if it is shared, and a 422 for a commit GitHub has never heard
# of would send them to audit a token that was fine.
PERMANENT_HINT = {
    401: "the token was rejected; check GITHUB_TOKEN and its actions:read / checks:read "
         "permissions",
    403: "GitHub refused the request; check the token's actions:read and checks:read "
         "permissions",
    404: "GitHub has no such repository, workflow or commit; check --repo and --sha",
    422: "GitHub refused the request as malformed; check --repo and --sha",
}


class ApiError(Exception):
    """A read of the GitHub API that did not answer; never read as "no failures".

    `retry_after` is what GitHub asked us to wait, in seconds, when it answered a
    rate limit; None means the response carried no rate-limit header at all.
    """

    def __init__(self, message: str, status: int = 0, retry_after: float | None = None,
                 policy: bool = False):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        # A refusal the gate made itself - a redirect hop it will not send the
        # token to - which no re-read can ever change. It is not a status GitHub
        # answered with, so it gets its own marker rather than a status number.
        self.policy = policy

    @property
    def throttled(self) -> bool:
        """Whether the response said "ask again later" rather than "you may not".

        A 429 always did: GitHub's own guidance for a secondary limit with no
        `retry-after` is to wait at least a minute before retrying, so it is a
        waiting problem even when it names no clock.
        """
        return self.status == 429 or self.retry_after is not None

    @property
    def permanent(self) -> bool:
        """Whether re-reading can never change the answer, so the wait is pointless."""
        if self.policy:
            return True
        if self.throttled:
            return False
        return self.status in PERMANENT_STATUS or self.status in RATE_LIMIT_STATUS

    @property
    def hint(self) -> str:
        """What the refusal actually means, so it does not send the operator to the
        wrong thing: a policy refusal is about the destination, not the token."""
        if self.policy:
            return ("the gate refuses to send the runner's token toward that host; "
                    "this is the destination rule, not a token or rate-limit problem")
        return PERMANENT_HINT.get(self.status, "the request was refused")


def throttle_wait(status: int, headers, now: float, body: str = "") -> float | None:
    """How long GitHub asked us to wait before reading again, or None if it did not.

    The header, not the status, is what says "throttled", because GitHub answers a
    rate limit with 403 as often as with 429: `retry-after` (seconds) for a secondary
    limit, `x-ratelimit-remaining: 0` plus `x-ratelimit-reset` (UTC epoch seconds)
    for a primary one, and a one-minute floor when GitHub says it is a rate limit but
    names no clock - a 429 always, and a 403 whose body says "rate limit", because
    GitHub's own guidance for a secondary limit answered with 403 and no headers is
    to wait at least a minute and retry. `headers` is the response's headers, or
    None; `body` is the response text, which is where such a 403 says what it is.
    """
    if status not in RATE_LIMIT_STATUS:
        return None
    retry_after = (headers.get("retry-after") or "").strip() if headers else ""
    if retry_after.isdigit():
        return max(1.0, float(retry_after))
    remaining = (headers.get("x-ratelimit-remaining") or "").strip() if headers else ""
    if remaining == "0":
        reset = (headers.get("x-ratelimit-reset") or "").strip()
        if reset.isdigit():
            return max(1.0, float(reset) - now)
        return 60.0
    if status == 429 or "rate limit" in body.lower():
        return 60.0
    return None


def api_root_problem(base: str) -> str | None:
    """Why this API root may not be sent the runner's token, or None if it may.

    `base` is an input - `--api-base` or `$GITHUB_API_URL` - and this is the one
    request in the gate that carries a credential, so the destination is checked
    before the token is put on it: https only, except for a loopback host, which is
    what the tests' stand-in API and a local proxy are. The repository treats a
    fetched base the same way (`server/research.py:369-376`, SECURITY.md): a base
    that does not speak http(s) is refused, and every redirect is re-checked - see
    `CheckedRedirects` below, which applies this to each hop.
    """
    try:
        parts = urllib.parse.urlsplit(base)
    except ValueError as exc:
        return f"{base!r} is not a URL ({exc})"
    if parts.username or parts.password:
        return (f"{base!r} carries credentials in its own URL; the token is attached "
                f"separately, and a root like this would send both to a host nobody "
                f"reviewed")
    if parts.scheme == "https" and parts.hostname:
        return None
    if parts.scheme == "http" and (parts.hostname or "").lower() in LOOPBACK_HOSTS:
        return None
    return (f"{base!r} is not an https API root, and the runner's token would be sent to "
            f"it; only https, or plain http to a loopback host, is allowed")


class RefusedRedirect(urllib.error.URLError):
    """A redirect hop `api_root_problem` refuses, which no re-read can make acceptable.

    A subclass of `URLError` so existing handlers still catch it, and raised
    where a plain `URLError` would be wrong: a DNS blip or a dropped connection
    may succeed on the next read, but a hop the root check has already refused
    will be refused the same way every time, and waiting the full `--wait-minutes`
    for that is an hour of polling a request the gate will not send.
    """


class CheckedRedirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only within the API root the token was checked for.

    Two rules, because this request carries a credential. Every hop must be an
    address `api_root_problem` allows - https, or plain http to a loopback host -
    and the hop must stay on the host of the root the token was checked for:
    urllib rebuilds the request from the original headers on every hop, and the
    stdlib does not document what a manually set `Authorization` does across a
    host change, so the guarantee cannot rest on it. A relative `Location:` is
    joined onto the request URL before either rule judges it, so an Enterprise
    endpoint under a subpath redirects to itself rather than being refused.
    """

    def __init__(self, base: str):
        super().__init__()
        self.root_host = urllib.parse.urlsplit(base).netloc

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: N802
        target = urllib.parse.urljoin(req.full_url, newurl)
        problem = api_root_problem(target)
        if problem:
            raise RefusedRedirect(f"refusing to follow a redirect to {target!r}: {problem}")
        host = urllib.parse.urlsplit(target).netloc
        if host and host != self.root_host:
            raise RefusedRedirect(
                f"refusing to follow a redirect from {self.root_host!r} to {host!r}: the "
                f"runner's token was checked for {self.root_host!r} only, and a hop to "
                f"another host is how a credential leaves the runner")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def suite_id_of(check_run: dict) -> object:
    """The check-suite id a check run reports, or None when it reports none."""
    suite = check_run.get("check_suite")
    return suite.get("id") if isinstance(suite, dict) else None


def in_suite(check_run: dict, run: dict) -> bool:
    """Whether a check run belongs to this workflow run, by a shared non-null id.

    Comparing `check_suite.id` against `check_suite_id` alone is also true when
    *both are missing* (review round 13): a run the API answered without
    `check_suite_id` would then absorb unrelated check runs for the same head
    SHA, and misclassify jobs, coverage and waiver decisions with them. One
    shared predicate - a suite id on both sides, or no match at all - so the
    deciding half and the list half cannot drift apart on it again.
    """
    cid = suite_id_of(check_run)
    rid = run.get("check_suite_id")
    return cid is not None and cid == rid


def clean(value: object) -> str:
    """One line of text from anywhere: whitespace collapsed, nothing reflowed.

    Everything the gate prints is assembled from strings it does not control - a
    run's `html_url`, a job name off the API, an API error body, a `reason` in the
    committed known-failures file - and both channels it writes to read their input:
    an Actions annotation is a single log line, and the job summary is markdown. A
    `reason` holding a newline therefore splits its own audit line there and opens a
    list or heading inside the summary. Collapsing the whitespace once, at the
    source, means one entry can never do that. Control and format characters go
    with them: `split()` folds whitespace only, so an ESC of an ANSI/OSC sequence,
    a NUL or a zero-width/RLO character would otherwise survive into an Actions
    annotation, the job log and the job summary - log injection (CWE-117) in the
    one audit line a human is promised to read at release time.
    """
    flat = " ".join(str(value).split())
    return "".join(c for c in flat if unicodedata.category(c) not in ("Cc", "Cf"))


# The markdown metacharacters that would turn a value the gate does not control -
# an API job name, a committed `reason` - into formatting inside the job summary,
# which GitHub renders as markdown: a link that mislabels its own target, a
# heading inside one audit row. The job log and the annotations are plain text, so
# only the summary rows are escaped, and `report()` does it per row.
_MD_ESCAPE = set("\\`*_[]<>|")


def md_escape(text: str) -> str:
    """Escape the markdown metacharacters in `text`, so it renders as the text it is."""
    return "".join("\\" + c if c in _MD_ESCAPE else c for c in text)


# A run of text that begins like a URL: https:// and up to the first character
# that cannot be part of one (space, angle, backtick, bracket, paren or quote).
_URL_SPAN = re.compile(r"https://[^\s<>`\[\]()\"']*")
# A URL this gate will emit verbatim: scheme, host, optional port, and only
# characters a URL path may hold. Anything else that looks like a URL is escaped
# like any other text, which keeps `md_escape_keep_urls` injection-safe.
_URL_SHAPE = re.compile(r"https://[\w.-]+(?::\d+)?(?:/[\w./?%&=+#~%-]*)?")


def md_escape_keep_urls(text: str) -> str:
    """`md_escape`, but a span that is already a plain https URL survives verbatim.

    Every summary row escapes the values it does not control, and `_` is one of
    the escaped characters - so a run URL whose owner or repository name contains
    one (`https://github.com/foo_bar/.../runs/11`) reached GitHub as
    `foo\\_bar`, either inside the autolinked href - a path that does not exist,
    with a stray backslash in the visible label - or truncating the link at the
    escape: the operator loses the only clickable route to the failing run in the
    one surface the gate exists to make triageable (review round 12). A span is
    emitted verbatim only when the whole span is a plain https URL, so the rule
    stays stricter than blanket escaping: anything that is not such a URL is
    escaped like any other text. The log and the annotations stay verbatim.
    """
    out: list[str] = []
    pos = 0
    for match in _URL_SPAN.finditer(text):
        # Sentence punctuation that follows a URL is not the URL's.
        url = match.group(0).rstrip(".,;:!?'")
        if _URL_SHAPE.fullmatch(url):
            out.append(md_escape(text[pos:match.start()]))
            out.append(url)
            pos = match.start() + len(url)
        # else: leave the span for the next md_escape call, with its surroundings
    out.append(md_escape(text[pos:]))
    return "".join(out)


def excerpt(text: str) -> str:
    """The first ERROR_BODY_CHARS of a response body, marked when it was cut.

    An excerpt that stops mid-sentence with no marker reads as GitHub's whole
    answer, and this text goes into a log line and into the job summary.
    """
    flat = clean(text)
    if len(flat) <= ERROR_BODY_CHARS:
        return flat
    return flat[:ERROR_BODY_CHARS - 1] + " \u2026 [cut at " + str(ERROR_BODY_CHARS) + " chars]"


def http_fetch(api: str, token: str):
    """A fetch(path, params) that GETs from the GitHub API and returns the JSON body.

    `api` is the runner's own API root ($GITHUB_API_URL, default api.github.com) or a
    value the operator passes to --api-base, so it is an input and it is checked
    before the token is attached (`api_root_problem`), and so is every redirect
    (`CheckedRedirects`). The request itself is a fixed set of GETs to that root.
    """
    # No environment proxy: HTTP(S)_PROXY would route this credentialed request to
    # a peer no destination check saw, which is the one thing the checks above exist
    # to prevent (server/research.py builds its opener the same way).
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         CheckedRedirects(api))

    def fetch(path: str, params: dict) -> object:
        url = f"{api}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "troubadour-release-ci-gate"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=headers)
        try:
            # The root was checked by api_root_problem() before the token was attached,
            # and CheckedRedirects re-checks every hop, so this is a fixed set of GETs
            # to an address that was verified above.
            with opener.open(req, timeout=REQUEST_TIMEOUT_S) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            raise ApiError(f"HTTP {exc.code} from {path}: {excerpt(raw)}", exc.code,
                           throttle_wait(exc.code, exc.headers, time.time(), raw)) from exc
        except RefusedRedirect as exc:
            # The destination rule, refused by this gate and not by GitHub: no
            # status, no retry, and permanent so the wait ends at the first read.
            raise ApiError(f"{path}: {exc.reason}", policy=True) from exc
        except (urllib.error.URLError, http.client.HTTPException, OSError,
                TimeoutError, json.JSONDecodeError) as exc:
            # A status-0 error is a transport failure - a DNS blip, a dropped
            # connection, an HTML error page - and those can fix themselves, so
            # they stay on the retried path. The one status-0 failure that
            # cannot is the refused redirect above, and it is marked permanent.
            # urllib only wraps the request half of the exchange (review round
            # 13): `h.getresponse()` and the body read sit outside its
            # `except OSError: raise URLError(...)` guard, so the ordinary
            # transient failures of a long-polling client - a
            # `RemoteDisconnected` when the API hangs up before the response
            # head, an `IncompleteRead` when a body is cut short, an `ssl`
            # error mid-read, a connection reset while paging - are not
            # `URLError` and would leave this as a bare exception the crash
            # wrapper routes to the revert-and-re-tag tail. `HTTPError` is a
            # `URLError` and is handled above, and `KeyboardInterrupt` /
            # `SystemExit` still propagate.
            raise ApiError(f"{path}: {exc}") from exc
    return fetch


def paged(fetch, path: str, params: dict, key: str = "") -> list[dict]:
    """Every item of a list endpoint, page by page, so a long history is not cut short.

    A page that repeats the ids of the pages before it adds nothing - a caching
    intermediary that ignores `page`, a stand-in replaying one fixture - and this
    runs inside `evaluate()`, before any wait bound applies, so paging such a list
    forever would end at GitHub's job limit with no verdict at all. The guard is
    about progress, not a count: a full page that brings nothing new raises, and
    the read then waits or refuses like every other failed read.
    """
    items: list[dict] = []
    seen: set = set()
    page = 1
    while True:
        body = fetch(path, {**params, "per_page": PAGE_SIZE, "page": page})
        # A 200 whose JSON is not the shape this endpoint answers - a list or a
        # scalar from a caching intermediary, or a gateway answering the API root
        # with its own JSON - is an unreadable read, not a crash: it raises like
        # one and joins the reads that wait or refuse with a reason, instead of
        # dying between run_gate and report() with a bare AttributeError that
        # leaves the job summary empty (review round 12).
        if key:
            if not isinstance(body, dict) or not isinstance(body.get(key), list):
                raise ApiError(f"{path}: page {page} was not the JSON object with a "
                               f"`{key}` list this endpoint answers; refusing to read "
                               f"the answer as results")
            batch = body[key]
        else:
            batch = body
        if not isinstance(batch, list) or any(not isinstance(item, dict) for item in batch):
            raise ApiError(f"{path}: page {page} was not the list of objects this "
                           f"endpoint answers; refusing to read the answer as results")
        ids = {item.get("id") for item in batch if isinstance(item, dict)}
        if ids and ids <= seen:
            raise ApiError(f"{path}: page {page} repeated ids already read, so the list is "
                           f"not moving; refusing to page the same answer forever")
        seen |= ids
        items += batch
        if len(batch) < PAGE_SIZE:
            return items
        page += 1
