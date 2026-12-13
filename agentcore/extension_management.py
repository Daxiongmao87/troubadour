"""Built-in account management. No code from a package is imported here."""

FILES = {"type": "object", "additionalProperties": {"type": "string"},
         "description": "SDK v1 text files including extension.toml, README.md and the entrypoint"}
TEXT = {"type": "string"}
PROBE = {"value": TEXT, "expected": {"type": "string", "description": "Exact expected string result"}}
ACTIONS = {
    "extension.list": ("Check existing installed tools before proposing a new one.", {}, []),
    "extension.create": ("Validate SDK source and preview its digest without installing it.",
                         {"files": FILES}, ["files"]),
    "extension.test": ("Ask to test this package once in isolation without installing it.",
                       {"files": FILES, **PROBE}, ["files", *PROBE]),
    "extension.install": ("Request account activation after a fresh isolated test. For managed work supply "
                          "project_id after final review and stakeholder acceptance of this exact digest.",
                          {"files": FILES, "project_id": {"type": "integer"}, **PROBE}, ["files", *PROBE]),
    "extension.rollback": ("Retest and restore a previously enabled digest after approval.",
                           {"digest": TEXT, **PROBE}, ["digest", *PROBE]),
}


def schemas(cfg):
    broker = cfg.get("_extension_broker")
    if not cfg.get("_extension_manage") or cfg.get("_depth") or broker is None or "_extension_uid" not in cfg:
        return []
    state = broker.status(cfg["_extension_uid"])
    cfg["_management_generation"] = state["generation"]
    if state["safe"]:
        return []
    return [{"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": props, "required": required,
                       "additionalProperties": False},
    }} for name, (description, props, required) in ACTIONS.items()]


def execute(uid, name, args, cfg):
    broker = cfg.get("_extension_broker")
    if (not cfg.get("_extension_manage") or cfg.get("_depth") or broker is None
            or cfg.get("_extension_uid") != uid or "_management_generation" not in cfg):
        return False, "Extension management unavailable"
    _, properties, required = ACTIONS[name]
    if not isinstance(args, dict) or set(args) - properties.keys() or not set(required) <= args.keys():
        return False, "Invalid extension arguments"
    return broker.manage(uid, name, args, cfg["_management_generation"], cfg["_gate"])
