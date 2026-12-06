"""Subagent-endpoint routing for turns (gh #75, #99).

Split out of :mod:`agentcore.loop` (CONTRIBUTING.md: no tracked file
over 1000 lines): the turn loop owns turns; this module owns choosing
which endpoint a turn's requests go to, and when a failed subagent
endpoint may fall back to the main model. ``agentcore.loop`` re-exports
:func:`subagent_cfg`, so existing ``from agentcore.loop import
subagent_cfg`` call sites are unchanged.
"""
from __future__ import annotations

import re


def subagent_cfg(main_cfg, *, allow_main_fallback=True):
    """gh #75: the subagent's own endpoint, or exactly today's cfg.

    Blank subagent settings are the common case: the returned dict is
    the parent cfg unchanged, so the feature stays invisible until it
    is used. A partial fill inherits the missing parts from the main
    model. Any override keeps the main triple as ``_fallback`` --
    run_turn spends it on exactly one retry if the subagent endpoint
    fails before the turn's first tool result -- unless
    ``allow_main_fallback`` is False: an autonomous job (gh #99) must
    never silently spend the interactive slot, so a down subagent
    endpoint defers the job instead of falling back to main. A
    foreground-invoked subagent (part of the person's own turn) keeps
    the fallback: it is the person's turn, not background work.
    """
    cfg = dict(main_cfg)
    if not (main_cfg.get("subagent_base_url")
            or main_cfg.get("subagent_api_key")
            or main_cfg.get("subagent_model")):
        return cfg
    cfg["base_url"] = (main_cfg.get("subagent_base_url")
                       or main_cfg.get("base_url", ""))
    cfg["api_key"] = (main_cfg.get("subagent_api_key")
                      or main_cfg.get("api_key", ""))
    cfg["model"] = (main_cfg.get("subagent_model")
                    or main_cfg.get("model", ""))
    if allow_main_fallback:
        cfg["_fallback"] = {"base_url": main_cfg.get("base_url", ""),
                            "api_key": main_cfg.get("api_key", ""),
                            "model": main_cfg.get("model", "")}
    return cfg


def _fallback_eligible(exc):
    """gh #75: retry on the main model only for failures a different
    client may answer differently -- a connection error or a 4xx
    refusal. A 429 is the host throttling the endpoint, so a second
    client inherits the same refusal; a 5xx is a host already down,
    and retrying there only adds load to it.
    """
    s = str(exc)
    if s.startswith("network error"):
        return True
    m = re.search(r"LLM HTTP (\d{3})", s)
    if not m:
        return False
    code = int(m.group(1))
    return 400 <= code < 500 and code != 429
