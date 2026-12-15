"""Probe one owner-entered endpoint without running tools or exposing provider errors."""
import json
import ipaddress
import socket
from contextlib import contextmanager
from urllib.parse import urlsplit

import requests

from agentcore import account_settings, client
from . import config
from .db import StoreError


def model_settings(body):
    cfg = {k: body.get(k, "") for k in ("base_url", "api_key", "model")}
    if not all(isinstance(v, str) for v in cfg.values()):
        raise StoreError("enter an address, key and model as text")
    cfg["base_url"] = cfg["base_url"].strip().rstrip("/")
    cfg["model"] = cfg["model"].strip()
    if cfg["api_key"].startswith("****"):
        raise StoreError("enter the full API key or leave it empty")
    try:
        parts = urlsplit(cfg["base_url"])
        valid = (parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
                 and parts.username is None and not parts.query and not parts.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise StoreError("enter the API base URL without credentials, query or fragment")
    cfg["_priority"] = "user"
    cfg["timeout"] = config.LLM_TIMEOUT_S or None
    cfg["_block_private_llm"] = not account_settings.can_use_private_endpoints("owner")
    if cfg["_block_private_llm"]:
        account_settings.check_public_endpoint(cfg["base_url"], resolve_required=True)
    return cfg


@contextmanager
def setup_connection(cfg):
    """Pin this probe to a checked IP, preserving HTTP and TLS identity."""
    parts = urlsplit(cfg["base_url"])
    secure = parts.scheme == "https"
    port = parts.port or (443 if secure else 80)
    try:
        host = parts.hostname.encode("idna").decode("ascii")
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(record[4][0]) for record in records]
    except (ValueError, OSError):
        addresses = []
    if not addresses:
        raise StoreError("cannot resolve the model address")
    restricted = cfg["_block_private_llm"] and not account_settings.is_allowlisted_private_host(host)
    if restricted:
        for address in addresses:
            if not (account_settings._is_public_ip(str(address))
                    or account_settings.is_allowlisted_private_host(str(address))):
                raise StoreError("private model address is blocked")
    with requests.Session() as session:
        session.trust_env = False
        authority = f"[{host}]" if ":" in host else host
        session.headers["Host"] = authority + (f":{port}" if parts.port else "")
        if secure:
            adapter = session.get_adapter("https://")
            adapter.init_poolmanager(1, 1, server_hostname=host, assert_hostname=host)
        address = addresses[0]
        numeric = f"[{address}]" if address.version == 6 else str(address)
        scheme = "https" if secure else "http"
        yield dict(cfg, _http=session, _origin=cfg["base_url"],
                   base_url=f"{scheme}://{numeric}:{port}{parts.path}",
                   _block_private_llm=restricted)


def model_ids(cfg):
    try:
        with client.model_catalog(cfg, cfg["timeout"]) as response:
            if response.status_code in (401, 403):
                raise StoreError("the provider refused access, check the key and address")
            if response.status_code != 200:
                return []
            return [row["id"] for row in response.json()["data"]
                    if isinstance(row, dict) and isinstance(row.get("id"), str)]
    except (requests.RequestException, client.LLMError, ValueError, KeyError, TypeError):
        return []


def probe(cfg):
    if not cfg["model"]:
        raise StoreError("enter the model identifier supplied by your provider")
    tool = {"type": "function", "function": {"name": "setup_check",
            "description": "Confirm tool support without any side effect.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}}
    try:
        result = client.chat(cfg, [{"role": "user", "content":
                                  "Call setup_check once with no arguments."}], tools=[tool])
    except client.LLMError as exc:
        if str(exc).startswith(("LLM HTTP 401:", "LLM HTTP 403:")):
            raise StoreError("the provider refused access, check the key and address") from None
        raise StoreError("connection failed, check the API address, model and tool support") from None
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise StoreError("unexpected response, check that the API supports chat completions") from None
    calls = result["tool_calls"]
    try:
        ok = (len(calls) == 1 and calls[0]["name"] == "setup_check"
              and json.loads(calls[0]["arguments"]) == {})
    except (ValueError, TypeError):
        ok = False
    if not ok:
        raise StoreError("no valid tool call received, try another model with tool support")
    caps = client.discover_capabilities(cfg)
    return {"context_window": caps.get("context_window"), "vision": caps.get("vision")}
