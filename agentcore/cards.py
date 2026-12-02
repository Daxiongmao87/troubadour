"""Validate declarative chat cards, normalize their graphs, and emit a stored event."""

import json
import math
from pathlib import Path

_CATALOG = json.loads((Path(__file__).resolve().parent.parent /
                       "web" / "cards.schema.json").read_text())
_TYPES = _CATALOG["$defs"]
_POINT_CAP = 120
_CARD_BYTES = 100_000
_COMPONENT_CAP = 48
_MAX_DEPTH = 24
_ARTIFACT_IMAGES = {"png", "jpeg", "jpg", "webp", "gif"}
_ATTACHMENT_IMAGES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_TYPES_BY_JSON = {"string": str, "integer": int, "object": dict, "array": list}

NAME = "card.emit"
SCHEMA = {"type": "function", "function": {
    "name": NAME,
    "description": "Emit a read-only visual card in chat using the listed component catalog.",
    "parameters": {"type": "object", "required": ["spec"], "additionalProperties": False,
                   "properties": {"spec": {"type": "object"}}}}}
REPLAY_ARGS = {"card": "Rendered separately in the transcript"}


class CardError(ValueError):
    """Invalid or out-of-scope card data."""


def prompt():
    """Describe the closed catalog and its fields without a second source."""
    items = [f"{kind}({', '.join(key for key in node['properties'] if key != 'type')})"
             for kind, node in _TYPES.items() if kind != "component"]
    return ("For visual reports use card.emit with spec={version:1, optional title, "
            "optional size (inline|normal|wide), components:[...]}. Each component "
            "has a type from this catalog and its named fields: " + ", ".join(items)
            + ". Chart kind is line, bar, or area. Image source is attachment or artifact, "
            "with an owned image id and alt text. Container layout is stack, row, or grid. "
            "No HTML, SVG or remote URLs in the card.")


def _validate(value, spec, path="spec", depth=0):
    if depth >= _MAX_DEPTH:
        raise CardError(f"{path}: the card is nested too deeply")
    ref = spec.get("$ref")
    if ref:
        spec = _TYPES[ref.rsplit("/", 1)[-1]]
    if "oneOf" in spec:
        kind = value.get("type") if isinstance(value, dict) else None
        if not isinstance(kind, str) or kind == "component" or kind not in _TYPES:
            raise CardError(f"{path}: unsupported component")
        return _validate(value, _TYPES[kind], path, depth + 1)
    if "const" in spec and (type(value) is not type(spec["const"]) or value != spec["const"]):
        raise CardError(f"{path}: expected {spec['const']!r}")
    kind = spec.get("type")
    if kind in _TYPES_BY_JSON and type(value) is not _TYPES_BY_JSON[kind]:
        raise CardError(f"{path}: expected {kind}")
    if "enum" in spec and value not in spec["enum"]:
        raise CardError(f"{path}: expected one of {', '.join(spec['enum'])}")
    if kind == "number" and (type(value) not in (float, int) or not math.isfinite(value)):
        raise CardError(f"{path}: expected a finite number")
    if kind in ("number", "integer") and not spec["minimum"] <= value <= spec["maximum"]:
        raise CardError(f"{path}: number outside the allowed range")
    if kind == "string" and not spec.get("minLength", 0) <= len(value) <= spec.get("maxLength", 1024):
        raise CardError(f"{path}: text length outside the allowed range")
    if kind == "object":
        props = spec["properties"]
        if spec["additionalProperties"] is False and value.keys() - props.keys():
            raise CardError(f"{path}: unexpected field")
        for key in spec["required"]:
            if key not in value:
                raise CardError(f"{path}.{key}: required field")
        return {key: _validate(item, props[key], f"{path}.{key}", depth + 1)
                for key, item in value.items()}
    if kind == "array":
        if not spec["minItems"] <= len(value) <= spec["maxItems"]:
            raise CardError(f"{path}: list length outside the allowed range")
        return [_validate(item, spec["items"], f"{path}[{i}]", depth + 1)
                for i, item in enumerate(value)]
    return value


def _components(nodes):
    for node in nodes:
        yield node
        yield from _components(node.get("children", []))


def _normalize(node, store, user_id):
    kind = node["type"]
    if kind == "image":
        if node["source"] == "attachment":
            row = store.attachment_get(node["id"])
            valid = row and row["mime"] in _ATTACHMENT_IMAGES
        else:
            row = store.artifact_get(node["id"])
            valid = row and row["kind"].lower().lstrip(".") in _ARTIFACT_IMAGES
        if not valid or row["user_id"] != user_id:
            raise CardError("image must name an image owned by this account")
    elif kind == "table":
        if any(len(row) != len(node["columns"]) for row in node["rows"]):
            raise CardError("each table row must have one cell per column")
    elif kind in ("chart", "sparkline"):
        values, labels = node["values"], node.get("labels")
        if labels is not None and len(labels) != len(values):
            raise CardError("chart labels must match the number of values")
        if len(values) > _POINT_CAP:
            indices = [round(i * (len(values) - 1) / (_POINT_CAP - 1))
                       for i in range(_POINT_CAP)]
            node["sampled_from"] = len(values)
            node["values"] = [values[i] for i in indices]
            if labels is not None:
                node["labels"] = [labels[i] for i in indices]


def emit_card(user_id, args, store, emit):
    """Store a validated card, with only its summary in the tool result."""
    if emit is None:
        return False, "there is no chat to receive a card"
    try:
        spec = _validate(args.get("spec"), _CATALOG)
        if len(json.dumps(spec).encode("utf-8")) > _CARD_BYTES:
            raise CardError("card exceeds the size limit")
        nodes = list(_components(spec["components"]))
        if len(nodes) > _COMPONENT_CAP:
            raise CardError("card has too many components")
        for node in nodes:
            _normalize(node, store, user_id)
    except (CardError, OverflowError, RecursionError) as exc:
        return False, f"Card rejected: {exc}"
    emit("card", {"spec": spec})
    points = sum(len(n.get("values", [])) for n in nodes)
    return True, f"Card shown: {len(nodes)} components, {points} plotted points."
