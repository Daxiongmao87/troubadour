"""Runtime configuration for the Troubadour server.

All values are environment-driven so the same binary runs in dev, on the
LAN, and under the test harness. Every default is overridable through the
environment; nothing here varies by deployment except the env vars below
(see .env.example for the documented list).
"""
import logging
import os
from pathlib import Path


def _load_env_file() -> None:
    """Fill unset ``TROUBADOUR_*`` variables from an env file, if there is one.

    The file is ``$TROUBADOUR_ENV_FILE`` or ``./.env`` (relative to the working
    directory; set the variable to an empty string to skip it). Lines are
    ``KEY=VALUE`` (an ``export`` prefix, blank lines, ``#`` comments and one
    layer of quotes are understood). The real environment always wins, and
    only ``TROUBADOUR_*`` names are read, so the file cannot redirect anything
    else in the process.
    """
    path = os.environ.get("TROUBADOUR_ENV_FILE", ".env")
    if not path or not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            key, sep, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if not sep or not key.startswith("TROUBADOUR_"):
                continue
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            os.environ.setdefault(key, value)


_load_env_file()


def _env(name, default):
    """Return os.environ[name] as text, or ``default`` when unset."""
    return os.environ.get(name, default)


def setup_logging() -> None:
    """Put one handler on the root logger (gh #60).

    Nothing in this process configured logging: every existing call site
    logged at WARNING or above, which Python's ``lastResort`` handler
    pushes to stderr regardless. That silent default would have dropped
    the compaction diagnostics #60 moved out of the transcript, because
    they are INFO. ``basicConfig`` is a no-op once a handler exists, so
    calling it here and again in ``__main__`` is safe and the earlier
    caller wins.

    ``TROUBADOUR_LOG_LEVEL`` names a ``logging`` level; an unrecognised
    name falls back to INFO rather than to a crash at boot.
    """
    level = getattr(logging, LOG_LEVEL, logging.INFO)
    logging.basicConfig(level=level,
                        format="%(asctime)s %(levelname)s %(name)s"
                               ": %(message)s")


# --- Logging ----------------------------------------------------------------
#: Level the app's own loggers write at. INFO is what the compaction
#: diagnostics need; WARNING restores the pre-#60 quiet.
LOG_LEVEL = _env("TROUBADOUR_LOG_LEVEL", "INFO").upper()


# --- Feed -------------------------------------------------------------------
#: Feed rows one page carries (gh #61). The table is append-only and had
#: no read cap at all, and the poll timer asked it for everything twice.
FEED_PAGE = int(_env("TROUBADOUR_FEED_PAGE", "100"))
#: Ceiling on a caller-chosen ``?limit=`` (audit R-3): the default page
#: is a politeness, this is the bound on what one request may demand.
FEED_MAX_PAGE = int(_env("TROUBADOUR_FEED_MAX_PAGE", "500"))

#: Web search, for the Feed's research and the assistant's web.search and
#: web.read tools. Built in: ddgs, a metasearch library that runs inside this
#: process (Bing, Yahoo and others; nothing to install beside Troubadour).
#: "off" turns search off: the Feed then writes nothing and the assistant is
#: not offered the web tools.
SEARCH = _env("TROUBADOUR_SEARCH", "ddgs").strip().lower()
#: An operator's own SearXNG-compatible endpoint (its base URL with the JSON
#: format enabled), searched instead of the built-in one. Trusted: it may be on
#: a private address. The pages results name are not (server/research.py).
SEARCH_URL = _env("TROUBADOUR_SEARCH_URL", "").strip().rstrip("/")
#: The built-in search's region and language (ddgs codes: us-en, uk-en, de-de,
#: wt-wt for no region).
SEARCH_REGION = _env("TROUBADOUR_SEARCH_REGION", "us-en").strip()
#: Let the research fetcher read private addresses. Off, and it should stay
#: off: a search result must not be able to point the server at its own
#: network. For a closed lab where the "internet" is internal.
RESEARCH_ALLOW_PRIVATE = _env("TROUBADOUR_RESEARCH_ALLOW_PRIVATE", "false") == "true"
#: Opt-in bounds on a Feed pass: interests researched and pages fetched
#: (0 = all of them). Seconds each fetch may take and the most of a page that
#: is read (KB) follow below.
RESEARCH_TOPICS = int(_env("TROUBADOUR_RESEARCH_TOPICS", "0"))
RESEARCH_FETCH_MAX = int(_env("TROUBADOUR_RESEARCH_FETCH_MAX", "0"))
#: A result is offered to the Feed writer only when its page could be read to
#: at least this many characters: a search snippet alone carries no facts, and
#: the posts written from one said nothing (a "trending list" with no names).
RESEARCH_EXCERPT_MIN_CHARS = int(_env("TROUBADOUR_RESEARCH_EXCERPT_MIN_CHARS", "400"))
RESEARCH_TIMEOUT_S = int(_env("TROUBADOUR_RESEARCH_TIMEOUT_S", "10"))
RESEARCH_PAGE_MAX_KB = int(_env("TROUBADOUR_RESEARCH_PAGE_MAX_KB", "1024"))
#: Source-page images kept per Feed pass (the page's own og:image, re-encoded
#: as a bounded JPEG and shown as the card's picture, like a link preview).
#: -1 (default) = every card gets one; 0 shows no pictures. Nothing is generated.
RESEARCH_IMAGES_MAX = int(_env("TROUBADOUR_RESEARCH_IMAGES_MAX", "-1"))

# --- Vision -----------------------------------------------------------------
#: Opt-in window (gh #76): when > 0, only the newest N human turns' image
#: attachments ride the request as image content parts, older ones are marked
#: "image not sent this turn". 0 (default) sends every picture-bearing turn.
IMAGE_TURNS = int(_env("TROUBADOUR_IMAGE_TURNS", "0"))

# --- HTTP surface -----------------------------------------------------------
#: Host address the server binds. 0.0.0.0 serves the LAN (the design target);
#: set TROUBADOUR_BIND=127.0.0.1 to keep the app on this machine, e.g. behind
#: a reverse proxy.
BIND = _env("TROUBADOUR_BIND", "0.0.0.0")  # the LAN by default; TROUBADOUR_BIND narrows it  # nosec B104
#: Port the HTTP+WS server listens on.
PORT = int(_env("TROUBADOUR_PORT", "8123"))

# --- State ------------------------------------------------------------------
#: SQLite database file.
DB_PATH = _env("TROUBADOUR_DB_PATH", "./data/troubadour.db")

#: Host-side secret vault file (gh #1). One 0600 JSON file holding the
#: named secrets the ``secret.exec`` tool pipes to command stdin. Defaults
#: next to the database: a test-private DB dir gets a test-private vault.
VAULT_PATH = _env("TROUBADOUR_VAULT_PATH",
                  str(Path(DB_PATH).with_name("vault.json")))
#: Account id that adopts a vault file written before secrets were
#: namespaced per account (audit S-1). Unset: such a file is kept but
#: served to nobody.
VAULT_LEGACY_OWNER = (int(_env("TROUBADOUR_VAULT_LEGACY_OWNER", "0")) or None)

#: Root of per-account sandbox state (persistent Linux-desktop sandboxes).
SANDBOX_ROOT = str(Path(_env("TROUBADOUR_SANDBOX_ROOT",
                             "./data/sandboxes")).resolve())
# --- Uploads ----------------------------------------------------------------
#: Where uploaded message attachments are written: a per-user directory
#: beneath UPLOAD_ROOT. The default sits under the sandbox parent so the
#: sandbox's own state root stays clean; the test suite overrides it to a
#: private temp dir.
#: Where the instance keeps its own Android app: the signed APK, its
#: build record (build.json) and the signing key it was made with
#: (scripts/build_android.sh). The key never leaves this directory, and
#: it must be kept: Android installs an update only over an app signed
#: with the same key.
ANDROID_DIR = _env("TROUBADOUR_ANDROID_DIR", "./data/android")
UPLOAD_ROOT = _env("TROUBADOUR_UPLOAD_ROOT",
                   str(Path(SANDBOX_ROOT).parent / "uploads"))
#: Opt-in per-file upload cap in MB. 0 (default) = no cap. When set it is
#: enforced while streaming: the instant a body crosses it, it is discarded.
MAX_UPLOAD_MB = int(_env("TROUBADOUR_MAX_UPLOAD_MB", "0"))

#: Optional decoded media duration ceiling in seconds.
MAX_MEDIA_SECONDS = int(_env("TROUBADOUR_MAX_MEDIA_SECONDS", "0"))

# --- Sandbox image / lifecycle ----------------------------------------------
#: Server-wide recovery override for package imports and extension work.
EXTENSIONS_DISABLED = _env("TROUBADOUR_EXTENSIONS_DISABLED", "0") == "1"

#: Provision both fields to allow isolated account tool grants.
EXTENSION_IMAGE = _env("TROUBADOUR_EXTENSION_IMAGE", "")
EXTENSION_OUTPUT_BYTES = _env("TROUBADOUR_EXTENSION_OUTPUT_BYTES", "")
#: Positive operator maxima for one package's declared resources; all required
#: once image and output are configured so a package cannot set live host caps.
EXTENSION_MAX_CPU_MILLIS = _env("TROUBADOUR_EXTENSION_MAX_CPU_MILLIS", "")
EXTENSION_MAX_MEMORY_BYTES = _env("TROUBADOUR_EXTENSION_MAX_MEMORY_BYTES", "")
EXTENSION_MAX_PROCESSES = _env("TROUBADOUR_EXTENSION_MAX_PROCESSES", "")
EXTENSION_MAX_SECONDS = _env("TROUBADOUR_EXTENSION_MAX_SECONDS", "")

#: Container image name for the virtualized Linux desktop.
SANDBOX_IMAGE = _env("TROUBADOUR_SANDBOX_IMAGE", "troubadour-sandbox:latest")
#: Seconds of inactivity before an idle container is stopped. Only used
#: in ``elastic`` mode; ``always-on`` turns the idle reaper off.
SANDBOX_IDLE_S = int(_env("TROUBADOUR_SANDBOX_IDLE_S", "1800"))
#: Sandbox lifecycle mode (gh #39): ``always-on`` (default) keeps every
#: account's desktop running - no idle reaper, a warm-start pass at app
#: startup - and only the user's Paused setting stops it. ``elastic`` is
#: the pre-#39 behavior: lazy start, idle stop after SANDBOX_IDLE_S.
SANDBOX_MODE = _env("TROUBADOUR_SANDBOX_MODE", "always-on").strip().lower()
if SANDBOX_MODE not in ("always-on", "elastic"):
    raise ValueError("TROUBADOUR_SANDBOX_MODE must be always-on or elastic,"
                     f" got {SANDBOX_MODE!r}")
#: idle_s handed to SandboxManager: 0 (reaper off) in always-on mode.
SANDBOX_MANAGER_IDLE_S = 0 if SANDBOX_MODE == "always-on" else SANDBOX_IDLE_S
#: Warm only accounts seen within this many days at startup; 0 warms
#: every account (audit H-1). A dormant account's sandbox still starts
#: lazily on its first turn.
WARM_ACTIVE_DAYS = int(_env("TROUBADOUR_WARM_ACTIVE_DAYS", "0"))
#: ...and never more than this many, most recently seen first (0 = no
#: cap). A bound on what a restart may start however many accounts look
#: recent: the live host had 761 "recent" accounts, all test runs.
WARM_MAX = int(_env("TROUBADOUR_WARM_MAX", "0"))
#: Minimum free disk (GB) the sandbox volume must retain. 0 (default) = none.
DISK_FLOOR_GB = int(_env("TROUBADOUR_DISK_FLOOR_GB", "0"))

# --- Session / auth ---------------------------------------------------------
#: Name of the session cookie.
COOKIE_NAME = _env("TROUBADOUR_COOKIE_NAME", "tb_session")
#: Seconds a session lasts before the cookie must be re-logged. Seven
#: days: at 24 h users were signed out mid-use every day, and the
#: dead tab's socket hammered the server until someone noticed.
SESSION_TTL_S = int(_env("TROUBADOUR_SESSION_TTL_S", "604800"))

# --- Exposure hardening -----------------------------------------------------
#: Who may create accounts: ``open`` (default), ``invite-owner`` (only the
#: owner can mint invite links), ``invite-user`` (any signed-in account can
#: mint invite links), or ``closed`` (CLI ``python -m server.adduser`` only).
REGISTRATION_MODES = ("open", "invite-owner", "invite-user", "closed")
REGISTRATION = _env("TROUBADOUR_REGISTRATION", "open").strip().lower()
if REGISTRATION not in REGISTRATION_MODES:
    raise ValueError(
        f"TROUBADOUR_REGISTRATION must be one of {REGISTRATION_MODES},"
        f" got {REGISTRATION!r}"
    )
#: Who may configure arbitrary private/LAN/loopback LLM endpoints (``base_url``
#: / ``subagent_base_url``): ``none`` (default — SSRF guard enforced for every
#: account including the owner; use ``TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS`` to
#: permit specific local/LAN model hosts), ``owner``, or ``all``.
ALLOW_PRIVATE_LLM_ENDPOINTS = _env(
    "TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS", "none"
).strip().lower()
if ALLOW_PRIVATE_LLM_ENDPOINTS not in ("none", "owner", "all"):
    raise ValueError(
        "TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS must be none, owner or all,"
        f" got {ALLOW_PRIVATE_LLM_ENDPOINTS!r}"
    )
#: Explicit host-side allowlist of private/LAN LLM hostnames, IPs, or CIDRs
#: (comma-separated, e.g. ``127.0.0.1,192.168.10.20``) permitted even when
#: ``TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS=none``.
ALLOWED_PRIVATE_LLM_HOSTS = tuple(
    h.strip().lower().rstrip(".")
    for h in _env("TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS", "").split(",")
    if h.strip()
)
#: Optional Docker runtime for per-account sandboxes (e.g. ``kata`` or
#: ``runsc``). Empty uses Docker's default runtime (``runc``).
SANDBOX_RUNTIME = _env("TROUBADOUR_SANDBOX_RUNTIME", "").strip()
#: Public DNS resolvers passed to sandbox containers so they never depend on
#: the host's LAN resolver when host/LAN egress is firewalled.
SANDBOX_DNS = tuple(
    ip.strip() for ip in _env("TROUBADOUR_SANDBOX_DNS", "1.1.1.1,9.9.9.9").split(",")
    if ip.strip()
)
#: When true, attach ``/dev/net/tun`` + ``NET_ADMIN`` to sandboxes so users can
#: run kernel-mode VPN clients (ZeroTier/WireGuard/OpenVPN) inside their own
#: sandbox while staying behind the host's outbound LAN/host firewall.
SANDBOX_ALLOW_VPN = _env("TROUBADOUR_SANDBOX_ALLOW_VPN", "false").lower() in (
    "1", "true", "yes"
)
#: When false (default), newly created ``troubadour`` Docker bridges disable
#: container-to-container traffic (``enable_icc=false``).
SANDBOX_ICC = _env("TROUBADOUR_SANDBOX_ICC", "false").lower() in (
    "1", "true", "yes"
)
#: Per-account sandbox resource ceilings (gh #29). Applied at container create
#: and reconciled live via ``docker update`` for memory, cpus, pids, and cpu
#: shares (shm_size takes effect on container create/reset).
#: Opt-in: empty / 0 means no ceiling (the host is the limit).
SANDBOX_MEMORY = _env("TROUBADOUR_SANDBOX_MEMORY", "").strip()
SANDBOX_CPUS = _env("TROUBADOUR_SANDBOX_CPUS", "").strip()
SANDBOX_PIDS = int(_env("TROUBADOUR_SANDBOX_PIDS", "0"))
SANDBOX_SHM = _env("TROUBADOUR_SANDBOX_SHM", "1g").strip() or "1g"
SANDBOX_CPU_SHARES = int(_env("TROUBADOUR_SANDBOX_CPU_SHARES", "0"))
#: Host RAM headroom (GB) required when admitting a sandbox that has a memory
#: ceiling. 0 (default) disables host-RAM admission control.
SANDBOX_RAM_RESERVE_GB = float(_env("TROUBADOUR_SANDBOX_RAM_RESERVE_GB", "0"))
#: Wrong passwords one (client, email) may submit within LOGIN_WINDOW_S
#: before further attempts - even with the right password - answer 429.
LOGIN_MAX_FAILURES = int(_env("TROUBADOUR_LOGIN_MAX_FAILURES", "8"))
LOGIN_WINDOW_S = int(_env("TROUBADOUR_LOGIN_WINDOW_S", "600"))
#: Sign-ups one client may make per hour; 0 (default) is unlimited, which
#: suits a trusted LAN. Set it, or close registration, on anything wider.
REGISTER_PER_HOUR = int(_env("TROUBADOUR_REGISTER_PER_HOUR", "0"))
#: ``Secure`` flag of the session cookie: ``auto`` (default) sets it when the
#: request arrived over https or through a proxy saying so
#: (``X-Forwarded-Proto: https``); ``true``/``false`` force it.
COOKIE_SECURE = _env("TROUBADOUR_COOKIE_SECURE", "auto").strip().lower()
if COOKIE_SECURE not in ("auto", "true", "false"):
    raise ValueError("TROUBADOUR_COOKIE_SECURE must be auto, true or false,"
                     f" got {COOKIE_SECURE!r}")
#: Extra Origins (comma-separated, e.g. ``https://tb.example.com``) allowed
#: to make state-changing requests and open WebSockets, for a reverse proxy
#: that rewrites the Host header. The request's own Host is always allowed.
TRUSTED_ORIGINS = tuple(o.strip().rstrip("/").lower() for o in
                        _env("TROUBADOUR_TRUSTED_ORIGINS", "").split(",")
                        if o.strip())

# --- Sandbox manager environment -------------------------------------------
# Any SandboxManager argument left as ``None`` falls back to its environment
# variable. These are the documented fallbacks; override by exporting them.
SANDBOX_ENV = {
    "SANDBOX_IMAGE": SANDBOX_IMAGE,
    "SANDBOX_IDLE_S": str(SANDBOX_IDLE_S),
    "DISK_FLOOR_GB": str(DISK_FLOOR_GB),
}

# --- Feature flags ----------------------------------------------------------
#: When true, chat messages are echoed straight back to the user's own chat
#: page immediately, before the assistant turn arrives.
ENABLE_MESSAGE_ECHO = _env("TROUBADOUR_ENABLE_MESSAGE_ECHO", "true") == "true"

#: When true, the cron runner thread starts with the app.
EVENT_PAYLOAD_BYTES = int(_env("TROUBADOUR_EVENT_PAYLOAD_BYTES", "0"))
EVENT_PENDING = int(_env("TROUBADOUR_EVENT_PENDING", "0"))
EVENT_PER_MINUTE = int(_env("TROUBADOUR_EVENT_PER_MINUTE", "0"))
EVENT_HTTP_TIMEOUT_S = max(1, int(_env("TROUBADOUR_EVENT_HTTP_TIMEOUT_S", "120")))
EVENT_RETRY_MAX_S = max(1, int(_env("TROUBADOUR_EVENT_RETRY_MAX_S", "3600")))
CRON_ENABLED = _env("TROUBADOUR_CRON_ENABLED", "true") == "true"
#: Seconds between cron runner passes.
CRON_TICK_S = int(_env("TROUBADOUR_CRON_TICK_S", "30"))
#: Opt-in socket timeout (seconds without a byte) for interactive LLM calls.
#: 0 (default) waits for the model as long as it takes; Stop ends the call.
LLM_TIMEOUT_S = int(_env("TROUBADOUR_LLM_TIMEOUT_S", "0"))
#: Advanced char floor on the history a request may carry (gh #49,
#: redefined by gh #58): when > 0 it caps history BELOW whatever the
#: token window allows. 0 no longer means "off" — it means "no extra
#: cap" — the token trigger alone decides. TROUBADOUR_COMPACT=off is
#: the explicit opt-out (it restores the pre-#58 behavior where a
#: blown window kills the chat).
COMPACT_CHARS = int(_env("TROUBADOUR_COMPACT_CHARS", "0"))
#: Per-host context window in tokens (gh #58): the middle of the
#: override chain account -> env -> endpoint discovery -> default.
#: 0 = unset: fall through to discovery.
CONTEXT_WINDOW = int(_env("TROUBADOUR_CONTEXT_WINDOW", "0"))
#: Built-in fallback window when nothing else answers (gh #58).
#: Deliberately small -- an unknown endpoint is assumed modest, so the
#: trigger fires early instead of killing the chat with a 400 -- but
#: it cannot go as low as the gh #58 proposal of 8192: a request's
#: fixed overhead is system prompt plus tool schemas (~9.4 KB of text,
#: ~4.7k tokens at the pessimistic 2.0 ratio), and 8192 minus the
#: 5120-token reserve leaves 3072. That budget is already overdrawn by
#: the request skeleton alone, so every turn of every chat would fold
#: on every undiscoverable endpoint, forever. 32768 is the smallest
#: value where the fixed cost fits and history still has real room;
#: an endpoint genuinely smaller than this is what the account
#: override and TROUBADOUR_CONTEXT_WINDOW exist for (owner decision
#: recorded in the changelog; the chain itself is unchanged).
CONTEXT_WINDOW_DEFAULT = int(_env("TROUBADOUR_CONTEXT_WINDOW_DEFAULT",
                                  "32768"))
#: Tokens reserved for the model's own reply when budgeting history
#: (gh #58).
MAX_OUTPUT_TOKENS = int(_env("TROUBADOUR_MAX_OUTPUT_TOKENS", "4096"))
#: Tokens of slack between the history budget and the window (gh #58)
#: — absorbs the calibration error of a ratio that is mid-converge.
COMPACT_MARGIN_TOKENS = int(_env("TROUBADOUR_COMPACT_MARGIN_TOKENS",
                                 "1024"))
#: Tokens charged against the context window for one attached image
#: (gh #62). An image part carries no text, so a request carrying a
#: screenshot used to measure as if the screenshot were not there and
#: the endpoint paid real tokens for it. agentcore/vision.py caps every
#: attachment at 1024px JPEG q85, so one frame is a bounded cost; a
#: mid-detail 1024px frame is around a thousand tokens on the vision
#: encoders this app talks to. It is configuration because which
#: endpoint is being talked to decides the number.
COMPACT_IMAGE_TOKENS = int(_env("TROUBADOUR_COMPACT_IMAGE_TOKENS", "1024"))
#: Explicit compaction opt-out (gh #58): "off" restores the pre-#58
#: behavior where a blown window kills the chat. Any other value = on.
COMPACT_ENABLED = _env("TROUBADOUR_COMPACT", "on").strip().lower() != "off"

#: When true, the nightly pass thread starts with the app.
NIGHTLY_ENABLED = _env("TROUBADOUR_NIGHTLY_ENABLED", "true") == "true"
#: #41: idle background chore that gives eligible side chats a concise
#: context-based title once without adding interactive latency.
AUTO_TITLE_ENABLED = _env("TROUBADOUR_AUTO_TITLE_ENABLED", "true") == "true"
AUTO_TITLE_MIN_CHARS = max(1, int(_env("TROUBADOUR_AUTO_TITLE_MIN_CHARS", "40")))
#: Opt-in: stop retrying a chat's title after this many failures. 0 (default)
#: never gives up; the backoff below only spaces the retries (capped at
#: 86400s), so a title lost to a down subagent endpoint is retried once
#: the endpoint recovers. No built-in ceiling is set: no requirement,
#: documented behaviour or verified dependency justifies dropping a
#: pending title, so operators opt in only if they want a bound.
AUTO_TITLE_MAX_FAILURES = max(0, int(_env("TROUBADOUR_AUTO_TITLE_MAX_FAILURES", "0")))
AUTO_TITLE_BACKOFF_S = max(1, int(_env("TROUBADOUR_AUTO_TITLE_BACKOFF_S", "300")))
#: gh #67: the heartbeat's clock belongs to the server (HEARTBEAT.md
#: owns only the content). A note found inside the quiet window
#: queues for the window end instead of speaking into the silence.
HEARTBEAT_TICK_S = int(_env("TROUBADOUR_HEARTBEAT_TICK_S", "1800"))
#: When true, the heartbeat thread starts with the app.
HEARTBEAT_ENABLED = _env("TROUBADOUR_HEARTBEAT_ENABLED", "true") == "true"
#: How often the Feed researches the account's interests and writes posts
#: (seconds). The Feed is a news feed: once a day left it empty for a day.
#: Hold discovery notifications to group posts published close together.
FEED_NOTIFY_BATCH_S = max(0, int(_env("TROUBADOUR_FEED_NOTIFY_BATCH_S", "120")))
FEED_REFRESH_S = int(_env("TROUBADOUR_FEED_REFRESH_S", str(4 * 3600)))
#: A Feed pass that failed (after its model calls' own retries) is due again
#: this many seconds later, instead of waiting out FEED_REFRESH_S.
FEED_RETRY_S = int(_env("TROUBADOUR_FEED_RETRY_S", "1800"))
#: Background model calls (the Feed, the nightly review, interests, the
#: heartbeat, project workers, scheduled tasks): nobody is waiting, so there is
#: no wall-clock cap. They stream, and are abandoned only after this many
#: seconds with no byte at all (every streamed token resets it).
BACKGROUND_IDLE_S = int(_env("TROUBADOUR_BACKGROUND_IDLE_S", "1800"))
#: ...and a transient failure (network, timeout, 408/409/425/429/5xx) is
#: retried this many times, first after BACKGROUND_BACKOFF_S, doubling each
#: time up to BACKGROUND_BACKOFF_MAX_S (15, 30, 60, 120 s): a reachable server
#: that struggles. Longer outages are the cool-down below, not a sleeping thread.
BACKGROUND_RETRIES = int(_env("TROUBADOUR_BACKGROUND_RETRIES", "4"))
BACKGROUND_BACKOFF_S = int(_env("TROUBADOUR_BACKGROUND_BACKOFF_S", "15"))
BACKGROUND_BACKOFF_MAX_S = int(_env("TROUBADOUR_BACKGROUND_BACKOFF_MAX_S", "120"))
#: An endpoint where nothing answers (or still failing after those retries) is
#: left alone by background work for a cool-down that doubles each time, from
#: ENDPOINT_COOLDOWN_S up to ENDPOINT_COOLDOWN_MAX_S; the loops try it again
#: after, so a dead endpoint never holds a thread.
ENDPOINT_COOLDOWN_S = int(_env("TROUBADOUR_ENDPOINT_COOLDOWN_S", "60"))
ENDPOINT_COOLDOWN_MAX_S = int(_env("TROUBADOUR_ENDPOINT_COOLDOWN_MAX_S", "1800"))
#: gh #68: the nightly memory-tidy pass. A file shorter than the
#: floor gets no LLM call at all; a reply outside
#: [MIN_RATIO, MAX_RATIO] of the file's current size is discarded -
#: the pass may shrink MEMORY.md, never gut or inflate it.
MEMORY_TIDY_FLOOR = int(_env("TROUBADOUR_MEMORY_TIDY_FLOOR", "2000"))
MEMORY_TIDY_MIN_RATIO = float(
    _env("TROUBADOUR_MEMORY_TIDY_MIN_RATIO", "0.25"))
MEMORY_TIDY_MAX_RATIO = float(
    _env("TROUBADOUR_MEMORY_TIDY_MAX_RATIO", "1.2"))
#: How long a page watch the user created by hand (gh #69 graduation)
#: stays current. A distilled interest expires on its chat evidence; a
#: manual watch is the owner's explicit request, so by default (0) it lasts
#: until retired. N > 0 gives it an N-second horizon.
WATCH_TTL_S = int(_env("TROUBADOUR_WATCH_TTL_S", "0"))

#: When true, the subagent.spawn tool is available.
SUBAGENT_ENABLED = _env("TROUBADOUR_SUBAGENT_ENABLED", "false") == "true"
#: gh #72: how often the project supervision scheduler wakes. Each
#: due project gets one supervision launch per wake.
PROJECT_TICK_S = int(_env("TROUBADOUR_PROJECT_TICK_S", "15"))
#: gh #72: master switch for the project supervision loop.
PROJECT_ENABLED = _env("TROUBADOUR_PROJECTS", "on").strip().lower() \
    != "off"
#: gh #79: isolated project desktop sessions inside the same account container.
#: 0 (default) never reaps an idle project desktop: a desktop is released when
#: its project finishes or is cancelled, which is what ends its use.
DESKTOP_IDLE_S = max(0, int(_env("TROUBADOUR_DESKTOP_IDLE_S", "0")))
DESKTOP_LEASE_S = max(10, int(_env("TROUBADOUR_DESKTOP_LEASE_S", "120")))
#: gh #296: the most time this server will spend on one remote-node call. 0 (the
#: default) imposes no ceiling of the server's own: a call is bounded by the
#: duration its caller declared (`params.timeout`, which the node honours) and by
#: the ceiling the node advertises for itself (`timeout_max_s`, 300 s in the
#: shipped node), and a call that declares nothing is bounded by that same
#: ceiling. An operator who wants a harder bound on the nodes they own opts in
#: here. A call that asks for more than the smaller of the two is refused the
#: moment it is made, naming the requested and the permitted number.
NODE_RPC_MAX_S = max(0.0, float(_env("TROUBADOUR_NODE_RPC_MAX_S", "0")))


def ensure_paths():
    """Create the data, sandbox, and uploads dirs if they do not yet exist."""
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    Path(SANDBOX_ROOT).mkdir(parents=True, exist_ok=True)
    Path(UPLOAD_ROOT).mkdir(parents=True, exist_ok=True)

# Country used for the public Steam storefront when checking game sales.
STEAM_WATCH_COUNTRY = _env("TROUBADOUR_STEAM_WATCH_COUNTRY", "US").upper()

# --- Server update management (#43) -----------------------------------------
#: Canonical GitHub repository checked for stable server releases.
UPDATE_REPO = _env("TROUBADOUR_UPDATE_REPO", "Daxiongmao87/troubadour").strip()
#: Cache duration (seconds) between automatic GitHub Releases checks.
UPDATE_CHECK_TTL_S = max(60, int(_env("TROUBADOUR_UPDATE_CHECK_TTL_S", "3600")))
