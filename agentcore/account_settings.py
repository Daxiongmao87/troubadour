"""Agent settings. Credentials are accepted only in an owner's approval response."""

import ipaddress
import json
import socket
from urllib.parse import urlsplit, urlunsplit

from server.storage.base import MAX_SETTING, StoreError

_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")


def can_use_private_endpoints(role: str | None) -> bool:
    """Whether an account with ``role`` may configure arbitrary private LLM URLs."""
    try:
        from server import config as _cfg
        policy = _cfg.ALLOW_PRIVATE_LLM_ENDPOINTS
    except Exception:  # noqa: BLE001
        policy = "none"
    if policy == "all":
        return True
    if policy == "owner":
        return (role or "member") == "owner"
    return False


def _allowed_private_hosts() -> tuple[str, ...]:
    try:
        from server import config as _cfg
        return tuple(getattr(_cfg, "ALLOWED_PRIVATE_LLM_HOSTS", ()) or ())
    except Exception:  # noqa: BLE001
        return ()


def is_allowlisted_private_host(host_or_ip: str) -> bool:
    """Return True if ``host_or_ip`` matches ``TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS``."""
    entries = _allowed_private_hosts()
    if not entries:
        return False
    target = (host_or_ip or "").strip().lower().rstrip(".")
    if not target:
        return False
    try:
        ip = ipaddress.ip_address(target.split("%")[0])
    except ValueError:
        ip = None
    for raw in entries:
        entry = raw.strip().lower().rstrip(".")
        if not entry:
            continue
        if target == entry:
            return True
        if ip is not None and "/" in entry:
            try:
                if ip in ipaddress.ip_network(entry, strict=False):
                    return True
            except ValueError:
                continue
    return False


def _is_public_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str.split("%")[0])
    except ValueError:
        return False
    return bool(ip.is_global and not ip.is_private and not ip.is_loopback
                and not ip.is_link_local and not ip.is_multicast
                and not ip.is_reserved and not ip.is_unspecified)


def check_public_endpoint(url: str, *, resolve_required: bool = False) -> str:
    """Ensure ``url`` is an HTTP(S) endpoint targeting public or allowlisted IPs.

    Raises :class:`StoreError` for loopback, RFC1918, CGNAT, link-local,
    overlay/private subnets, or hostnames resolving to non-public addresses
    unless explicitly allowlisted via ``TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS``.
    """
    parts = _url_parts(url)
    if not parts or parts.username is not None or parts.password is not None:
        raise StoreError("endpoint must be a plain HTTP(S) URL without embedded credentials")
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if is_allowlisted_private_host(host):
        return url
    if not host or host == "localhost" or any(host.endswith(s) for s in _BLOCKED_HOST_SUFFIXES):
        raise StoreError(
            "model endpoints must use a public internet address; "
            "private or local network addresses are blocked unless allowlisted on the server"
        )
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not _is_public_ip(host):
            raise StoreError(
                "model endpoints must use a public internet address; "
                "private or local network addresses are blocked unless allowlisted on the server"
            )
        return url
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError as exc:
        if resolve_required:
            raise StoreError(f"endpoint hostname could not be resolved: {exc}") from exc
        return url
    if not infos and resolve_required:
        raise StoreError("endpoint hostname resolved to no addresses")
    for info in infos:
        addr = info[4][0]
        if not _is_public_ip(addr) and not is_allowlisted_private_host(addr):
            raise StoreError(
                "model endpoints must use a public internet address; "
                "this address resolves to a private or local network"
            )
    return url

_ROUTINE = {
    "show_reasoning": {"type": "string", "enum": ["off", "collapsed", "expanded"]},
    "vision": {"type": "string", "enum": ["off", "auto", "on"]},
    "compact_chars": {"type": "integer"},
    "context_window": {"type": "integer"},
    "cross_chat_reads": {"type": "boolean"},
    "proactive": {"type": "string", "enum": ["off", "only-important", "all"]},
    "quiet_hours": {"type": "object", "properties": {
        "on": {"type": "boolean"}, "start": {"type": "string"}, "end": {"type": "string"}},
        "required": ["on", "start", "end"], "additionalProperties": False},
}
_SENSITIVE = {key: {"type": "string"} for key in (
    "base_url", "model", "subagent_base_url", "subagent_model", "policy")}
_FIELDS = {**_ROUTINE, **_SENSITIVE}
_KEYS = {"main": "api_key", "subagent": "subagent_api_key"}

SCHEMAS = [{"type": "function", "function": {
    "name": name, "description": description,
    "parameters": {"type": "object", "properties": props,
                   "additionalProperties": False}}}
    for name, description, props in (
        ("settings.get", "Read this account's agent settings. Keys are never returned.", {}),
        ("settings.set", "Update the specified settings. Endpoint, model, policy, "
         "and credential changes ask the owner to approve. Set capture_key to "
         "main or subagent to let the owner enter that endpoint's key in the "
         "approval card. Never put a key in chat or tool arguments.",
         {"fields": {"type": "object", "properties": _FIELDS, "additionalProperties": False},
          "capture_key": {"type": "string", "enum": list(_KEYS)}}),
    )]


def parse(args):
    """Validate proposal shape before it enters an approval or transcript."""
    if not isinstance(args, dict) or set(args) - {"fields", "capture_key"}:
        raise StoreError("unknown settings argument")
    fields, capture = args.get("fields", {}), args.get("capture_key")
    if not isinstance(fields, dict) or set(fields) - _FIELDS.keys():
        raise StoreError("the proposal includes a field the agent cannot set")
    if capture is not None and (not isinstance(capture, str) or capture not in _KEYS):
        raise StoreError("capture_key must be main or subagent")
    if not fields and capture is None:
        raise StoreError("specify settings or request a key")
    quiet = fields.get("quiet_hours")
    if "quiet_hours" in fields and (not isinstance(quiet, dict)
                                   or set(quiet) != {"on", "start", "end"}):
        raise StoreError("quiet_hours needs on, start and end")
    for key in ("base_url", "subagent_base_url"):
        if key not in fields or fields[key] == "":
            continue
        if not isinstance(fields[key], str) or any(c.isspace() for c in fields[key]):
            raise StoreError(f"{key} must be an HTTP(S) URL")
        parts = _url_parts(fields[key])
        if (not parts or parts.username is not None or parts.query or parts.fragment):
            raise StoreError(f"{key} must be an HTTP(S) URL without embedded credentials")
    return dict(fields), capture


def sensitive(args):
    """Determine the gate from the whole settings proposal."""
    fields, capture = parse(args)
    return bool(capture or _SENSITIVE.keys() & fields.keys())


def public(store, user_id):
    """Allow-listed account settings with key-presence flags only."""
    row = store.settings_get(user_id)
    view = {key: row.get(key) for key in (*_FIELDS, "agent_name")}
    quiet = view["quiet_hours"]
    if isinstance(quiet, str):
        view["quiet_hours"] = json.loads(quiet)
    for field in ("base_url", "subagent_base_url"):
        parts = _url_parts(view[field])
        view[field] = urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1],
                                  parts.path, "", "")) if parts else ""
    for col in _KEYS.values():
        view[col + "_set"] = bool(row.get(col))
    return view


def _url_parts(url):
    try:
        parts = urlsplit(url or "")
        port = parts.port  # validate the parsed port as well as the host
    except (AttributeError, TypeError, ValueError):
        return None
    if parts.scheme in ("http", "https") and parts.hostname and port != 0:
        return parts
    return None


def _destination(url):
    parts = _url_parts(url)
    if parts:
        return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
    return None


def purpose(args):
    """Name the exact proposed changes and credential target on the card."""
    fields, capture = parse(args)
    text = "Change settings"
    if fields:
        text += " — " + ", ".join(f"{key} = {json.dumps(value)}"
                                   for key, value in fields.items())
    if capture:
        text += f". Enter a new {capture} endpoint API key to approve."
    return text


def apply(store, user_id, args, *, secret=None, approved=False):
    """Apply an approved proposal through the settings store."""
    fields, capture = parse(args)
    if sensitive(args) and not approved:
        raise StoreError("this settings change needs fresh owner approval")
    if capture and (not isinstance(secret, str) or not secret.strip()
                    or len(secret) > MAX_SETTING or secret.startswith("****")):
        raise StoreError("enter a valid API key in the approval")
    user = store.get_user(user_id)
    if not can_use_private_endpoints((user or {}).get("role")):
        for url_key in ("base_url", "subagent_base_url"):
            if fields.get(url_key):
                check_public_endpoint(fields[url_key], resolve_required=False)
    with store._lock:
        before = store.settings_get(user_id)
        after = {**before, **fields}
        for prefix, col in _KEYS.items():
            url_key = "base_url" if prefix == "main" else "subagent_base_url"
            old_url = before[url_key] or before["base_url"]
            new_url = after[url_key] or after["base_url"]
            if capture == prefix and not new_url:
                raise StoreError(f"configure the {prefix} endpoint before saving its key")
            old_key = before[col] or (before["api_key"] if prefix == "subagent" else "")
            if _destination(old_url) == _destination(new_url) or not old_key:
                continue
            if prefix == "subagent" and not after["subagent_base_url"] and not before[col]:
                # Inheriting the main URL and key continues to match the main account.
                continue
            if capture != prefix:
                raise StoreError(f"a new {prefix} destination needs a new API key from the owner")
        if capture:
            fields[_KEYS[capture]] = secret
        store.settings_put(user_id, fields)
    return public(store, user_id)


def prompt_line(settings):
    """Describe the configured models without echoing endpoint credentials."""
    if settings.get("_using_shared_llm"):
        return ("Main model: server shared endpoint (managed by the server owner). "
                "Use settings.get for account configuration and settings.set to propose changes.")
    main = _url_parts(settings.get("base_url"))
    sub = _url_parts(settings.get("subagent_base_url"))
    model = settings.get("model") or "unset"
    worker = settings.get("subagent_model") or model
    main_host = main.hostname if main else "unset"
    sub_host = sub.hostname if sub else main_host
    return (f"Main model: {model}, endpoint: {main_host}. "
            f"Subagent model: {worker}, endpoint: {sub_host}. "
            "Use settings.get for account configuration and settings.set to propose changes.")
