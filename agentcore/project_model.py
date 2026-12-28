"""Fixed worker-role runs, separate from existing per-request routing."""
from .loop_subagent import subagent_cfg, project_cfg


def subagent_configured(cfg):
    return any(cfg.get("subagent_" + k) for k in ("base_url", "api_key", "model"))


def fixed_route(main, role):
    if role == "main":
        return dict(main)
    if role != "subagent" or not subagent_configured(main):
        raise ValueError("The running worker's subagent route is not configured")
    return subagent_cfg(main, allow_main_fallback=False)


def worker_route(main, project, store):
    """Start on the chosen default, preserving explicit legacy routing.

    Fixed defaults and explicit routing changes select the next managed
    stint; legacy workers enter fixed mode on the next turn. Once pinned,
    the role cannot change except on promotion.
    """
    uid, pid, stint = project["user_id"], project["id"], project["stint"]
    run = store.project_model_run(uid, pid, stint)
    if run is None:
        role = main.get("project_worker_default")
        if not role or project.get("model_routing"):
            return project_cfg(main, project.get("model_routing"))
        if role == "subagent" and not subagent_configured(main):
            role = "main"
        cfg = fixed_route(main, role)
        if not cfg.get("base_url") or not cfg.get("model"):
            raise ValueError("Set the LLM base URL and model in Settings")
        run = store.project_model_begin(uid, pid, project["chat_id"], stint, role, cfg.get("model", ""))
        if run is None:
            raise ValueError("The project worker changed before its model could be selected")
    return fixed_route(main, "main" if run["promoted_model"] is not None else run["initial_role"])


def refresh_worker_route(main, project, store):
    """Return only a committed promotion's transport, at a safe round boundary."""
    run = store.project_model_run(project["user_id"], project["id"], project["stint"])
    if not run or run["promoted_model"] is None:
        return None
    # The config captured when the turn began is authoritative for that
    # turn. If the owner changed the main model meanwhile, the next turn
    # resolves the current configured model instead of mislabelling a call.
    if main.get("model") != run["promoted_model"]:
        return None
    return {**{k: main.get(k, "") for k in ("base_url", "model", "api_key")},
            "token_ratio": store.settings_token_ratio(project["user_id"]).get(main.get("model"))}
