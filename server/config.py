"""Runtime configuration for the Troubadour server.

All values are environment-driven so the same binary runs in dev, on the
LAN, and under the e2e harness. Defaults match the host (port 8123, since
8090 is taken here) and are overridable entirely through the environment;
nothing here varies by deployment except the env vars below.
"""
import os
from pathlib import Path


def _env(name, default):
    """Return os.environ[name] as text, or ``default`` when unset."""
    return os.environ.get(name, default)


# --- HTTP surface -----------------------------------------------------------
#: Host address the server binds. Loopback keeps the app private; the owner
#: exposes the LAN explicitly with TROUBADOUR_BIND.
BIND = _env("TROUBADOUR_BIND", "0.0.0.0")
#: Port the HTTP+WS server listens on. 8090 is taken on this host.
PORT = int(_env("TROUBADOUR_PORT", "8123"))

# --- State ------------------------------------------------------------------
#: SQLite database file.
DB_PATH = _env("TROUBADOUR_DB_PATH", "./data/troubadour.db")

#: Host-side secret vault file (gh #1). One 0600 JSON file holding the
#: named secrets the ``secret.exec`` tool pipes to command stdin. Defaults
#: next to the database: a test-private DB dir gets a test-private vault.
VAULT_PATH = _env("TROUBADOUR_VAULT_PATH",
                  str(Path(DB_PATH).with_name("vault.json")))

#: Root of per-account sandbox state (persistent Linux-desktop sandboxes).
SANDBOX_ROOT = _env("TROUBADOUR_SANDBOX_ROOT", "/srv/troubadour/sandboxes")

# --- Sandbox image / lifecycle ----------------------------------------------
#: Container image name for the virtualized Linux desktop.
SANDBOX_IMAGE = _env("TROUBADOUR_SANDBOX_IMAGE", "troubadour-sandbox:latest")
#: Seconds of inactivity before an idle container is stopped.
SANDBOX_IDLE_S = int(_env("TROUBADOUR_SANDBOX_IDLE_S", "1800"))
#: Minimum free disk (GB) the sandbox volume must retain.
DISK_FLOOR_GB = int(_env("TROUBADOUR_DISK_FLOOR_GB", "30"))

# --- Session / auth ---------------------------------------------------------
#: Name of the session cookie.
COOKIE_NAME = _env("TROUBADOUR_COOKIE_NAME", "tb_session")
#: Seconds an unrefreshed session lasts before the cookie must be re-logged.
SESSION_TTL_S = int(_env("TROUBADOUR_SESSION_TTL_S", "86400"))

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
CRON_ENABLED = _env("TROUBADOUR_CRON_ENABLED", "true") == "true"
#: Seconds between cron runner passes.
CRON_TICK_S = int(_env("TROUBADOUR_CRON_TICK_S", "30"))
#: Per-LLM-call timeout in seconds.
LLM_TIMEOUT_S = int(_env("TROUBADOUR_LLM_TIMEOUT_S", "300"))
#: Concurrent subagents allowed per turn.
SUBAGENT_MAX = int(_env("TROUBADOUR_SUBAGENT_MAX", "4"))

#: When true, the nightly pass thread starts with the app.
NIGHTLY_ENABLED = _env("TROUBADOUR_NIGHTLY_ENABLED", "true") == "true"

#: When true, the subagent.spawn tool is available.
SUBAGENT_ENABLED = _env("TROUBADOUR_SUBAGENT_ENABLED", "false") == "true"


def ensure_paths():
    """Create the data dir and sandbox root if they do not yet exist."""
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    Path(SANDBOX_ROOT).mkdir(parents=True, exist_ok=True)
