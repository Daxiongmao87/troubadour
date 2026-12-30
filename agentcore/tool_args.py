"""Pre-dispatch validation of model tool arguments against declared schemas."""
from __future__ import annotations

_ARGUMENT_SCHEMAS = None

#: Tools whose handler intentionally normalizes unwrapped top-level fields
#: (card.emit accepts a spec directly or a template plus values) and reports
#: its own bounded ``Card rejected: ...`` message from inside dispatch.
_LENIENT_UNKNOWN = {"card.emit"}

#: Shell-family tools whose handler subscripts ``args["cmd"]``. A present but
#: empty or non-string ``cmd`` would otherwise dispatch (or leak a raw
#: AttributeError repr), so it is rejected here before dispatch.
_CMD_TOOLS = {"shell", "shell.readonly", "secret.exec"}


def _argument_schemas():
    """Lazy static name -> parameter schema map (tools imports this module)."""
    global _ARGUMENT_SCHEMAS
    if _ARGUMENT_SCHEMAS is None:
        from . import account_settings, cards, tools
        schemas = (list(tools.TOOL_SCHEMAS) + list(cards.SCHEMAS)
                   + list(account_settings.SCHEMAS)
                   + list(getattr(tools, "_IDENTITY_SCHEMAS", [])))
        _ARGUMENT_SCHEMAS = {
            s["function"]["name"]: s["function"].get("parameters") or {}
            for s in schemas
        }
    return _ARGUMENT_SCHEMAS


def argument_error(name, args):
    """Return an actionable error for malformed model arguments, else None.

    Checks the declared schema before dispatch so a missing or misnamed
    argument names the tool, the missing argument and the allowed keys
    instead of leaking a raw Python exception repr. Unknown tools
    (extensions, dynamic triggers) stay with their own dispatchers.
    """
    schema = _argument_schemas().get(name)
    if schema is None:
        return None
    props = schema.get("properties") or {}
    required = schema.get("required") or []
    allowed = ", ".join(sorted(props)) or "none"
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return f"{name}: arguments must be an object (allowed: {allowed})"
    missing = [key for key in required if key not in args]
    unexpected = ([] if name in _LENIENT_UNKNOWN
                  else sorted(key for key in args if key not in props))
    if not missing and not unexpected:
        if name in _CMD_TOOLS:
            cmd = args.get("cmd")
            if not isinstance(cmd, str) or not cmd.strip():
                return (f"{name}: 'cmd' must be a non-empty string "
                        f"(allowed: {allowed})")
        return None
    problems = []
    if missing:
        if len(missing) == 1:
            problems.append(f"missing required argument {missing[0]!r}")
        else:
            problems.append("missing required arguments "
                            + ", ".join(repr(key) for key in missing))
    if unexpected:
        problems.append("unexpected argument(s): " + ", ".join(unexpected))
    return f"{name}: " + "; ".join(problems) + f" (allowed: {allowed})"
