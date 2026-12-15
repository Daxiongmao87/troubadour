"""Managed project work cycles, TODO DAG ledger, and dynamic validations (#79).

One mixin of :class:`server.db.Store`: holds no state of its own and reaches
SQLite through ``self._conn`` and ``self._lock``.

Enforces:
- Persisted work cycle + TODO decomposition before worker dispatch.
- Enforced TODO state machine transitions and stale/duplicate attempt rejection.
- Five mandatory baseline validation considerations per TODO
  (``local``, ``holistic``, ``scope``, ``security``, ``journey_map``) plus
  manager-defined custom categories, with explicit justified ``N/A`` required
  for omitted categories (a missing category is rejected, never treated as N/A).
- Anti-bypass guards:
  * ``failed`` / ``blocked`` checks cannot be downgraded to ``not_applicable``
    without an explicit auditable plan revision + review justification.
  * Stakeholder-origin criteria (``origin='owner'``) cannot be removed or
    weakened without ``stakeholder_authorized=True``.
  * Revising criteria bumps ``criteria_version`` and marks prior passed
    validations ``stale``.
  * Integration changes reopen accepted TODOs (and dependents) into
    ``remediation`` while preserving full history.
- Computed 4-stage progress directly from persisted state (never model estimates).
"""
from __future__ import annotations

import hashlib
import json
import time

from .base import StoreError, _rolls_back

BASELINE_CATEGORIES = ("local", "holistic", "scope", "security", "journey_map")
TODO_STATES = (
    "pending", "ready", "queued", "in_progress", "verification",
    "manager_review", "remediation", "blocked", "accepted", "cancelled",
)
CYCLE_STATES = (
    "planning", "active", "final_review", "remediation",
    "submitted", "accepted", "cancelled",
)
VAL_STATUSES = (
    "pending", "running", "passed", "failed", "blocked",
    "not_applicable", "stale",
)

# Allowed state transitions for TODO items (strict state machine).
_TODO_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"ready", "blocked", "cancelled"},
    "ready": {"queued", "in_progress", "blocked", "cancelled"},
    "queued": {"in_progress", "ready", "blocked", "cancelled"},
    "in_progress": {"verification", "manager_review", "blocked", "remediation", "ready", "cancelled"},
    "verification": {"manager_review", "remediation", "blocked", "cancelled"},
    "manager_review": {"accepted", "remediation", "blocked", "cancelled"},
    "remediation": {"ready", "queued", "in_progress", "blocked", "cancelled"},
    "blocked": {"ready", "remediation", "cancelled"},
    "accepted": {"remediation"},  # reopened when integration/criteria change
    "cancelled": set(),
}


def _jload(raw, default):
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return default


def _norm_criteria(raw) -> list[dict]:
    out = []
    for item in (raw if isinstance(raw, list) else []):
        if isinstance(item, str):
            text, origin = item.strip(), "manager"
        elif isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            origin = str(item.get("origin") or "manager").strip().lower()
        else:
            continue
        if not text:
            continue
        out.append({
            "text": text,
            "origin": origin if origin in ("owner", "manager") else "manager",
        })
    return out


def _validate_plan_entries(raw_plan) -> list[dict]:
    """Validate a TODO's dynamic validation plan before delegation.

    Every one of the 5 baseline categories must be explicitly addressed:
    either a concrete check (condition + method + required_evidence + threshold)
    or explicit ``not_applicable: true`` with a non-empty ``na_reason``.
    Custom categories beyond the baseline 5 are preserved with the same contract.
    """
    if not isinstance(raw_plan, list) or not raw_plan:
        raise StoreError(
            "validation_plan must explicitly address all 5 baseline categories: "
            + ", ".join(BASELINE_CATEGORIES)
        )
    out: list[dict] = []
    seen: set[str] = set()
    for entry in raw_plan:
        if not isinstance(entry, dict):
            raise StoreError("each validation_plan entry must be an object")
        cat = str(entry.get("category") or "").strip().lower().replace(" ", "_")
        if not cat or len(cat) > 48:
            raise StoreError("validation category must be 1..48 characters")
        if cat in seen:
            raise StoreError(f"duplicate validation category {cat!r}")
        seen.add(cat)
        is_na = (
            bool(entry.get("not_applicable"))
            or entry.get("required") is False
            or str(entry.get("status") or "").lower() == "not_applicable"
        )
        if is_na:
            reason = str(entry.get("na_reason") or "").strip()
            if len(reason) < 8:
                raise StoreError(
                    f"category {cat!r} marked not_applicable requires a clear na_reason (>= 8 chars)"
                )
            out.append({
                "category": cat,
                "condition_text": "",
                "method_text": "",
                "required_evidence": "",
                "threshold_text": "",
                "journey_refs": [],
                "status": "not_applicable",
                "na_reason": reason,
            })
        else:
            cond = str(entry.get("condition") or entry.get("condition_text") or "").strip()
            meth = str(entry.get("method") or entry.get("method_text") or "").strip()
            ev = str(entry.get("required_evidence") or "").strip()
            thr = str(entry.get("threshold") or entry.get("threshold_text") or "").strip()
            if not (cond and meth and ev and thr):
                raise StoreError(
                    f"applicable category {cat!r} requires condition, method, "
                    "required_evidence, and threshold before delegation"
                )
            jrefs = [str(x).strip() for x in (entry.get("journey_refs") or []) if str(x).strip()]
            out.append({
                "category": cat,
                "condition_text": cond,
                "method_text": meth,
                "required_evidence": ev,
                "threshold_text": thr,
                "journey_refs": jrefs,
                "status": "pending",
                "na_reason": "",
            })
    missing = [c for c in BASELINE_CATEGORIES if c not in seen]
    if missing:
        raise StoreError(
            "validation_plan is missing required baseline consideration(s): "
            + ", ".join(missing)
            + " (define a check or mark not_applicable=true with na_reason)"
        )
    return out


class WorkCyclesMixin:
    """Persistent work cycles, TODO dependency graphs, revisions, and dynamic validations."""

    @_rolls_back
    def cycle_create(self, project_id: int, *, stakeholder_request: str,
                     scope: str, todos: list[dict], plan_summary: str = "",
                     constraints: list[str] | None = None,
                     deliverables: list[str] | None = None,
                     final_criteria: list[dict] | None = None,
                     actor: str = "manager", rationale: str = "initial plan") -> dict:
        """Create a persisted work cycle and validated TODO DAG before worker dispatch."""
        pid = int(project_id)
        if not isinstance(todos, list) or not todos:
            raise StoreError("a work cycle requires at least one TODO item")
        req_text = str(stakeholder_request or "").strip()
        scope_text = str(scope or "").strip()
        if not req_text or not scope_text:
            raise StoreError("stakeholder_request and scope are required")

        # Validate DAG keys, dependencies, criteria, and 5-category validation plans first.
        parsed_todos = self._parse_tasks(todos)
        keys = [td["key"] for td in parsed_todos]
        self._validate_graph(parsed_todos)

        now = time.time()
        with self._lock:
            last_num = self._conn.execute(
                "SELECT COALESCE(MAX(cycle_num), 0) FROM project_cycles WHERE project_id = ?",
                (pid,),
            ).fetchone()[0]
            cycle_num = int(last_num) + 1
            cur = self._conn.execute(
                "INSERT INTO project_cycles (project_id, cycle_num, stakeholder_request, "
                "scope, constraints_json, deliverables_json, plan_summary, final_criteria_json, "
                "status, revision, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', 1, ?, ?)",
                (pid, cycle_num, req_text, scope_text,
                 json.dumps([str(c) for c in (constraints or [])]),
                 json.dumps([str(d) for d in (deliverables or [])]),
                 str(plan_summary or ""),
                 json.dumps(_norm_criteria(final_criteria or [])),
                 now, now),
            )
            cycle_id = cur.lastrowid
            for td in parsed_todos:
                init_state = "ready" if not td["dependencies"] else "pending"
                self._insert_task(pid, cycle_id, td, init_state, now, 1)
            self._conn.execute(
                "INSERT INTO project_plan_revisions (project_id, cycle_id, revision, actor, "
                "rationale, diff_json, stakeholder_authorized, created_at) "
                "VALUES (?, ?, 1, ?, ?, ?, 0, ?)",
                (pid, cycle_id, actor, str(rationale),
                 json.dumps({"event": "cycle_created", "todos": keys}), now),
            )
            self._conn.commit()
        return self.cycle_get(cycle_id)

    @staticmethod
    def _parse_role(t):
        specialist = t.get("specialist")
        if specialist is not None:
            if (not isinstance(specialist, dict) or set(specialist) != {"role", "brief", "artifact"}
                    or any(not isinstance(v, str) or not v.strip() for v in specialist.values())):
                raise StoreError("a specialist needs exactly role, brief and artifact as nonempty text")
            specialist = {k: v.strip() for k, v in specialist.items()}
        return specialist

    @staticmethod
    def _parse_tasks(todos):
        keys: list[str] = []
        parsed_todos: list[dict] = []
        for idx, t in enumerate(todos, 1):
            if not isinstance(t, dict):
                raise StoreError(f"todo #{idx} must be an object")
            key = str(t.get("key") or f"T{idx}").strip()
            if not key or key in keys:
                raise StoreError(f"duplicate or empty todo key {key!r}")
            keys.append(key)
            title = str(t.get("title") or "").strip()
            assignment = str(t.get("assignment") or "").strip()
            if not title or not assignment:
                raise StoreError(f"todo {key!r} requires title and assignment")
            crit = _norm_criteria(t.get("acceptance_criteria"))
            if not crit:
                raise StoreError(f"todo {key!r} requires at least one acceptance criterion")
            vplan = _validate_plan_entries(t.get("validation_plan"))
            raw_deps = t.get("dependencies") if t.get("dependencies") is not None else t.get("depends_on")
            deps = [str(d).strip() for d in (raw_deps or []) if str(d).strip()]
            parsed_todos.append({
                "specialist": WorkCyclesMixin._parse_role(t),
                "key": key, "title": title, "assignment": assignment,
                "dependencies": deps, "acceptance_criteria": crit,
                "validation_plan": vplan,
            })

        return parsed_todos

    def _validate_graph(self, parsed_todos):
        key_set = {t["key"] for t in parsed_todos}
        for td in parsed_todos:
            bad = [d for d in td["dependencies"] if d not in key_set or d == td["key"]]
            if bad:
                raise StoreError(f"todo {td['key']!r} has invalid dependencies: {bad}")
        roles, artifacts = {}, set()
        for task in parsed_todos:
            spec = task.get("specialist")
            if not spec:
                continue
            if spec["artifact"] in artifacts:
                raise StoreError("specialist artifact labels must be unique in this cycle")
            artifacts.add(spec["artifact"])
            if roles.setdefault(spec["role"], spec["brief"]) != spec["brief"]:
                raise StoreError("a specialist role must have one stable brief")
        self._assert_acyclic(parsed_todos)

    @_rolls_back
    def _insert_task(self, pid, cycle_id, td, init_state, now, revision):
        tcur = self._conn.execute(
            "INSERT INTO project_todos (project_id, cycle_id, key, title, assignment, "
            "dependencies_json, acceptance_criteria_json, validation_plan_json, state, "
            "attempts, evidence_json, review_history_json, criteria_version, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '[]', '[]', 1, ?, ?)",
            (pid, cycle_id, td["key"], td["title"], td["assignment"],
             json.dumps(td["dependencies"]),
             json.dumps(td["acceptance_criteria"]),
             json.dumps(td["validation_plan"]),
             init_state, now, now),
        )
        todo_id = tcur.lastrowid
        if td.get("specialist"):
            self._conn.execute(
                "INSERT INTO project_specialists(todo_id, assignment_json) VALUES (?,?)",
                (todo_id, json.dumps(td["specialist"])))
        for vp in td["validation_plan"]:
            self._conn.execute(
                "INSERT INTO project_validations (project_id, cycle_id, todo_id, category, "
                "condition_text, method_text, required_evidence, threshold_text, journey_refs_json, "
                "status, na_reason, evidence_refs_json, revision) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?)",
                (pid, cycle_id, todo_id, vp["category"], vp["condition_text"],
                 vp["method_text"], vp["required_evidence"], vp["threshold_text"],
                 json.dumps(vp["journey_refs"]), vp["status"], vp["na_reason"], revision),
            )

    @staticmethod
    def cycle_revision(cycle):
        """Bind edits to the reviewed graph, including runtime task changes."""
        return hashlib.sha256(json.dumps(cycle, sort_keys=True).encode()).hexdigest()

    @_rolls_back
    def cycle_replan(self, project_id, expected, todos, drop, rationale):
        """Apply one manager edit to unstarted work, retaining the original rows."""
        cycle = self.cycle_latest(project_id)
        if not cycle or cycle["status"] not in ("active", "remediation", "planning"):
            raise StoreError("replanning requires an active cycle")
        if expected != self.cycle_revision(cycle):
            raise StoreError("stale graph, inspect project.cycle status before replanning")
        if not isinstance(rationale, str) or not rationale.strip():
            raise StoreError("replanning requires a rationale")
        if not isinstance(todos, list) or not isinstance(drop, list):
            raise StoreError("todos and drop must be arrays")
        existing = {t["key"]: t for t in cycle["todos"]}
        active = {k: t for k, t in existing.items() if t["state"] != "cancelled"}
        accepted = {k for k, t in active.items() if t["state"] == "accepted"}
        added, changed, removed = {}, {}, []

        def editable(key):
            task = active.get(key)
            if not task or task["state"] not in ("ready", "pending") or task["attempts"]:
                raise StoreError(f"only unstarted tasks can be changed or dropped: {key!r}")
            return task

        for key in drop:
            if not isinstance(key, str) or key in removed:
                raise StoreError("drop requires distinct task keys")
            task = editable(key)
            if any(c["origin"] == "owner" for c in task["acceptance_criteria"]):
                raise StoreError("cannot drop a stakeholder requirement")
            removed.append(key)
            del active[key]

        seen = set(removed)
        for item in todos:
            if not isinstance(item, dict) or not isinstance(item.get("key"), str):
                raise StoreError("each graph edit requires a task key")
            key = item["key"].strip()
            if not key or key in seen:
                raise StoreError("duplicate or empty graph edit key")
            seen.add(key)
            if "depends_on" in item and "dependencies" in item:
                raise StoreError("specify dependencies once")
            deps = item.get("dependencies", item.get("depends_on", []))
            if not isinstance(deps, list) or any(not isinstance(d, str) or not d.strip() for d in deps):
                raise StoreError("dependencies must be an array of task keys")
            if key not in existing:
                if set(item) - {"key", "title", "assignment", "dependencies", "depends_on",
                                "acceptance_criteria", "validation_plan", "specialist"}:
                    raise StoreError("new tasks require plan fields only")
                added[key] = self._parse_tasks([item])[0]
                active[key] = added[key]
                continue
            task = editable(key)
            if set(item) - {"key", "dependencies", "depends_on", "assignment", "specialist"}:
                raise StoreError("existing tasks allow only assignment, specialist and dependency edits")
            before = {k: task[k] for k in ("assignment", "dependencies")}
            before["specialist"] = task.get("specialist")
            after = before.copy()
            if "specialist" in item:
                after["specialist"] = self._parse_role(item)
            if "assignment" in item:
                if not isinstance(item["assignment"], str) or not item["assignment"].strip():
                    raise StoreError("assignment must be nonempty text")
                after["assignment"] = item["assignment"].strip()
            if "dependencies" in item or "depends_on" in item:
                after["dependencies"] = [d.strip() for d in deps]
            if before != after:
                changed[key] = {"before": before, "after": after}
                active[key] = {**task, **after}

        if not active or not (added or removed or changed):
            raise StoreError("a graph revision needs a change and at least one active task")
        self._validate_graph(list(active.values()))
        now, cid, version = time.time(), cycle["id"], cycle["revision"] + 1
        for key in removed:
            self._conn.execute("UPDATE project_todos SET state = 'cancelled', updated_at = ? WHERE id = ?",
                               (now, existing[key]["id"]))
        for key in changed:
            task = active[key]
            before, after = changed[key]["before"], changed[key]["after"]
            if before["specialist"] != after["specialist"]:
                if task.get("specialist_draft"):
                    changed[key]["previous_draft"] = task["specialist_draft"]
                self._conn.execute("DELETE FROM project_specialists WHERE todo_id=?", (task["id"],))
                if task.get("specialist"):
                    self._conn.execute(
                        "INSERT INTO project_specialists(todo_id, assignment_json) VALUES (?,?)",
                        (task["id"], json.dumps(task["specialist"])))
            state = "ready" if accepted.issuperset(task["dependencies"]) else "pending"
            self._conn.execute(
                "UPDATE project_todos SET assignment = ?, dependencies_json = ?, state = ?, "
                "updated_at = ? WHERE id = ?",
                (task["assignment"], json.dumps(task["dependencies"]), state, now, task["id"]))
        for task in added.values():
            state = "ready" if accepted.issuperset(task["dependencies"]) else "pending"
            self._insert_task(project_id, cid, task, state, now, version)
        diff = {"event": "graph_revised", "added": added, "changed": changed, "dropped": removed}
        self._conn.execute(
            "INSERT INTO project_plan_revisions (project_id, cycle_id, revision, actor, rationale, "
            "diff_json, stakeholder_authorized, created_at) VALUES (?, ?, ?, 'manager', ?, ?, 0, ?)",
            (project_id, cid, version, rationale.strip(), json.dumps(diff), now))
        self._conn.execute(
            "UPDATE project_cycles SET revision = ?, final_review_json = NULL, updated_at = ? WHERE id = ?",
            (version, now, cid))
        updated = self.cycle_get(cid)
        self._conn.commit()
        return updated

    @staticmethod
    def _assert_acyclic(todos: list[dict]) -> None:
        graph = {t["key"]: list(t["dependencies"]) for t in todos}
        visiting: set[str] = set()
        visited: set[str] = set()

        def dfs(k: str) -> None:
            if k in visiting:
                raise StoreError(f"dependency cycle detected involving {k!r}")
            if k in visited:
                return
            visiting.add(k)
            for dep in graph.get(k, ()):
                dfs(dep)
            visiting.remove(k)
            visited.add(k)

        for k in graph:
            dfs(k)

    def cycle_latest(self, project_id: int) -> dict | None:
        row = self._conn.execute(
            "SELECT id FROM project_cycles WHERE project_id = ? "
            "ORDER BY cycle_num DESC LIMIT 1",
            (int(project_id),),
        ).fetchone()
        return self.cycle_get(row["id"]) if row else None

    def cycle_list(self, project_id: int) -> list[dict]:
        rows = self._conn.execute(
            "SELECT id FROM project_cycles WHERE project_id = ? ORDER BY cycle_num DESC",
            (int(project_id),),
        ).fetchall()
        return [self.cycle_get(r["id"]) for r in rows]

    def cycle_get(self, cycle_id: int) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM project_cycles WHERE id = ?", (int(cycle_id),),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["constraints"] = _jload(d.pop("constraints_json", "[]"), [])
        d["deliverables"] = _jload(d.pop("deliverables_json", "[]"), [])
        d["final_criteria"] = _jload(d.pop("final_criteria_json", "[]"), [])
        d["final_review"] = _jload(d.pop("final_review_json", None), None)
        d["todos"] = self._cycle_todos(int(cycle_id))
        d["revisions"] = [
            {**dict(r), "diff": _jload(r["diff_json"], {})}
            for r in self._conn.execute(
                "SELECT id, revision, actor, rationale, diff_json, "
                "stakeholder_authorized, created_at FROM project_plan_revisions "
                "WHERE cycle_id = ? ORDER BY id ASC", (int(cycle_id),),
            ).fetchall()
        ]
        d["progress"] = self._compute_progress(d)
        return d

    def _cycle_todos(self, cycle_id: int) -> list[dict]:
        rows = self._conn.execute(
            "SELECT t.*, s.assignment_json, s.draft_json FROM project_todos t "
            "LEFT JOIN project_specialists s ON s.todo_id=t.id WHERE t.cycle_id=? ORDER BY t.id ASC",
            (int(cycle_id),),
        ).fetchall()
        vals_by_todo: dict[int, list[dict]] = {}
        for v in self._conn.execute(
            "SELECT * FROM project_validations WHERE cycle_id = ? ORDER BY id ASC",
            (int(cycle_id),),
        ).fetchall():
            vd = dict(v)
            vd["journey_refs"] = _jload(vd.pop("journey_refs_json", "[]"), [])
            vd["evidence_refs"] = _jload(vd.pop("evidence_refs_json", "[]"), [])
            vals_by_todo.setdefault(vd["todo_id"], []).append(vd)
        out = []
        for r in rows:
            td = self._specialist_fields(r)
            td["dependencies"] = _jload(td.pop("dependencies_json", "[]"), [])
            td["acceptance_criteria"] = _jload(td.pop("acceptance_criteria_json", "[]"), [])
            td["validation_plan"] = _jload(td.pop("validation_plan_json", "[]"), [])
            td["evidence"] = _jload(td.pop("evidence_json", "[]"), [])
            td["review_history"] = _jload(td.pop("review_history_json", "[]"), [])
            td["validations"] = vals_by_todo.get(td["id"], [])
            out.append(td)
        return out

    @staticmethod
    def _compute_progress(cycle: dict) -> dict:
        """Compute 4-stage progress strictly from persisted state."""
        active = [t for t in cycle["todos"] if t["state"] != "cancelled"]
        total = len(active)
        impl_done = sum(1 for t in active if t["state"] in ("verification", "manager_review", "accepted"))
        ver_done = 0
        for t in active:
            req = [v for v in t["validations"] if v["status"] != "not_applicable"]
            if req and all(v["status"] == "passed" for v in req):
                ver_done += 1
        mgr_done = sum(1 for t in active if t["state"] == "accepted")
        blocked = [t["key"] for t in active if t["state"] == "blocked"]
        fr = cycle.get("final_review") or {}
        return {
            "total": total,
            "implemented": impl_done,
            "verified": ver_done,
            "manager_accepted": mgr_done,
            "final_review_passed": fr.get("status") == "passed",
            "stakeholder_accepted": bool(cycle.get("stakeholder_accepted_at")),
            "blocked_todos": blocked,
        }

    @staticmethod
    def _specialist_fields(row):
        td = dict(row)
        assignment, draft = td.pop("assignment_json"), td.pop("draft_json")
        if assignment:
            td["specialist"] = json.loads(assignment)
            if draft:
                td["specialist_draft"] = json.loads(draft)
        return td

    @_rolls_back
    def save_specialist_draft(self, project_id, task_id, expected, draft):
        from ..work_cycle_engine import task_revision
        project = self.project_get(project_id)
        cycle = self.cycle_latest(project_id)
        if not project or project["status"] != "running" or self.paused(project["user_id"]):
            raise StoreError("specialist project stopped")
        task = next((t for t in (cycle or {}).get("todos", []) if t["id"] == task_id), None)
        if (not task or not task.get("specialist") or cycle["status"] not in ("active", "remediation")
                or task_revision(task) != expected):
            raise StoreError("stale specialist draft")
        self._conn.execute("UPDATE project_specialists SET draft_json=? WHERE todo_id=?",
                           (json.dumps(draft), task_id))
        self._conn.commit()

    def todo_get(self, todo_id: int) -> dict | None:
        row = self._conn.execute(
            "SELECT t.*, s.assignment_json, s.draft_json FROM project_todos t "
            "LEFT JOIN project_specialists s ON s.todo_id=t.id WHERE t.id=?", (int(todo_id),),
        ).fetchone()
        if not row:
            return None
        td = self._specialist_fields(row)
        td["dependencies"] = _jload(td.pop("dependencies_json", "[]"), [])
        td["acceptance_criteria"] = _jload(td.pop("acceptance_criteria_json", "[]"), [])
        td["validation_plan"] = _jload(td.pop("validation_plan_json", "[]"), [])
        td["evidence"] = _jload(td.pop("evidence_json", "[]"), [])
        td["review_history"] = _jload(td.pop("review_history_json", "[]"), [])
        vals = []
        for v in self._conn.execute(
            "SELECT * FROM project_validations WHERE todo_id = ? ORDER BY id ASC",
            (int(todo_id),),
        ).fetchall():
            vd = dict(v)
            vd["journey_refs"] = _jload(vd.pop("journey_refs_json", "[]"), [])
            vd["evidence_refs"] = _jload(vd.pop("evidence_refs_json", "[]"), [])
            vals.append(vd)
        td["validations"] = vals
        return td

    @_rolls_back
    def todo_transition(self, todo_id: int, new_state: str, *,
                        expected_attempt: int | None = None,
                        blocked_reason: str | None = None,
                        deliverable_ref: str | None = None,
                        evidence: list[dict] | None = None,
                        review_entry: dict | None = None, _commit=True) -> dict:
        """Enforce TODO state transitions and reject stale/duplicate completions."""
        if new_state not in TODO_STATES:
            raise StoreError(f"invalid todo state {new_state!r}")
        now = time.time()
        with self._lock:
            cur_td = self.todo_get(todo_id)
            if cur_td is None:
                raise StoreError("todo not found")
            if expected_attempt is not None and int(expected_attempt) != int(cur_td["attempts"]):
                raise StoreError(
                    f"stale or duplicate completion rejected (attempt {expected_attempt} != {cur_td['attempts']})"
                )
            old_state = cur_td["state"]
            if new_state != old_state and new_state not in _TODO_TRANSITIONS.get(old_state, set()):
                raise StoreError(f"illegal todo transition {old_state!r} -> {new_state!r}")
            if cur_td["dependencies"] and new_state in (
                    "ready", "queued", "in_progress", "verification", "manager_review", "accepted"):
                accepted = {r["key"] for r in self._conn.execute(
                    "SELECT key FROM project_todos WHERE cycle_id = ? AND state = 'accepted'",
                    (cur_td["cycle_id"],))}
                if not accepted.issuperset(cur_td["dependencies"]):
                    raise StoreError("TODO must wait for manager acceptance of its dependencies")
            attempts = int(cur_td["attempts"]) + (1 if new_state == "in_progress" else 0)
            ev_list = list(cur_td["evidence"])
            if evidence:
                ev_list.extend(evidence)
            hist = list(cur_td["review_history"])
            if review_entry:
                hist.append({**review_entry, "at": now})
            accepted_at = now if new_state == "accepted" else (
                None if new_state == "remediation" else cur_td.get("accepted_at")
            )
            self._conn.execute(
                "UPDATE project_todos SET state = ?, attempts = ?, blocked_reason = ?, "
                "deliverable_ref = COALESCE(?, deliverable_ref), evidence_json = ?, "
                "review_history_json = ?, accepted_at = ?, updated_at = ? WHERE id = ?",
                (new_state, attempts,
                 str(blocked_reason or "") if new_state == "blocked" else None,
                 deliverable_ref, json.dumps(ev_list),
                 json.dumps(hist), accepted_at, now, int(todo_id)),
            )
            if new_state == "accepted":
                self._promote_ready_todos(cur_td["cycle_id"], now, cur_td["key"])
            if _commit:
                self._conn.commit()
        return self.todo_get(todo_id)

    @_rolls_back
    def _promote_ready_todos(self, cycle_id: int, now: float, accepted_key: str) -> None:
        rows = self._conn.execute(
            "SELECT id, key, state, dependencies_json FROM project_todos WHERE cycle_id = ?",
            (int(cycle_id),),
        ).fetchall()
        accepted = {r["key"] for r in rows if r["state"] == "accepted"}
        for r in rows:
            deps = _jload(r["dependencies_json"], [])
            if accepted_key not in deps or not accepted.issuperset(deps):
                continue
            # The last missing input gives the child a fresh revision even
            # when its existing remediation history still needs attention.
            state = "ready" if r["state"] == "pending" else r["state"]
            if state in ("ready", "remediation", "blocked"):
                self._conn.execute(
                    "UPDATE project_todos SET state = ?, updated_at = ? WHERE id = ?",
                    (state, now, r["id"]),
                )

    @_rolls_back
    def todo_record_validation(self, todo_id: int, category: str, status: str, *,
                               evidence_refs: list | None = None,
                               deliverable_state: str = "",
                               checked_by: str = "worker",
                               na_reason: str = "",
                               audited_revision: bool = False, _commit=True) -> dict:
        """Record a validation result; block unauthorized failed/blocked -> N/A bypass."""
        cat = str(category or "").strip().lower().replace(" ", "_")
        st = str(status or "").strip().lower()
        if st not in VAL_STATUSES:
            raise StoreError(f"invalid validation status {st!r}")
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM project_validations WHERE todo_id = ? AND category = ?",
                (int(todo_id), cat),
            ).fetchone()
            if row is None:
                raise StoreError(f"validation category {cat!r} is not in this TODO's plan")
            prev = row["status"]
            if st == "not_applicable":
                if prev in ("failed", "blocked") and not audited_revision:
                    raise StoreError(
                        f"cannot downgrade {prev} validation {cat!r} to not_applicable "
                        "without an audited plan revision and review rationale"
                    )
                if len(str(na_reason or "").strip()) < 8:
                    raise StoreError("marking not_applicable requires na_reason (>= 8 chars)")
            if st == "passed":
                refs = [x for x in (evidence_refs or []) if x]
                if not refs:
                    raise StoreError(
                        f"passing validation {cat!r} requires concrete evidence_refs "
                        "(tool event seq, command/output, artifact, snapshot, or revision)"
                    )
                if not str(deliverable_state or "").strip():
                    raise StoreError(
                        f"passing validation {cat!r} requires deliverable_state identifying what was tested"
                    )
            self._conn.execute(
                "UPDATE project_validations SET status = ?, na_reason = ?, "
                "evidence_refs_json = ?, deliverable_state = ?, checked_at = ?, "
                "checked_by = ? WHERE id = ?",
                (st, str(na_reason or row["na_reason"] or ""),
                 json.dumps(list(evidence_refs or _jload(row["evidence_refs_json"], []))),
                 str(deliverable_state or row["deliverable_state"] or ""),
                 now, str(checked_by), row["id"]),
            )
            if _commit:
                self._conn.commit()
        return self.todo_get(todo_id)

    @_rolls_back
    def todo_revise(self, todo_id: int, *, rationale: str, actor: str = "manager",
                    deliverable_ref=None, expected_revision=None,
                    acceptance_criteria: list[dict] | None = None,
                    validation_plan: list[dict] | None = None,
                    stakeholder_authorized: bool = False,
                    allow_downgrade_na: bool = False) -> dict:
        """Revise a TODO's criteria or validation plan with auditable history.

        - Preserves stakeholder-origin criteria unless ``stakeholder_authorized=True``.
        - Changing criteria bumps ``criteria_version`` and marks passed validations ``stale``.
        - Downgrading a failed/blocked validation to N/A requires both non-empty
          ``rationale`` and explicit ``allow_downgrade_na=True`` (recorded in revisions).
        """
        rat = str(rationale or "").strip()
        if len(rat) < 8:
            raise StoreError("plan revision requires a clear rationale (>= 8 chars)")
        now = time.time()
        with self._lock:
            td = self.todo_get(todo_id)
            if td is None:
                raise StoreError("todo not found")
            cyc = self._conn.execute(
                "SELECT revision FROM project_cycles WHERE id = ?", (td["cycle_id"],),
            ).fetchone()
            new_rev = int(cyc["revision"]) + 1
            diff: dict = {"todo_key": td["key"]}
            new_cver = int(td["criteria_version"])
            plan_changed = False
            deliverable_status: str | None = None

            from ..work_cycle_engine import task_revision
            if expected_revision is not None and task_revision(td) != expected_revision:
                raise StoreError(
                    "stale TODO revision, read the current task and evidence before reporting")

            if deliverable_ref is not None:
                latest = self.cycle_latest(td["project_id"])
                if (not latest or latest["id"] != td["cycle_id"]
                        or latest["status"] not in ("active", "remediation")):
                    raise StoreError(
                        "artifact replacement requires an active or remediation work cycle; "
                        "if the cycle is closed, reopen the task with project.cycle reopen_todo")
                if td["state"] != "accepted":
                    raise StoreError(
                        f"artifact replacement requires an accepted task; {td['key']} is {td['state']}")
                if not isinstance(deliverable_ref, str) or not deliverable_ref.strip():
                    raise StoreError("a replacement needs a nonempty deliverable_ref")
                normalized = deliverable_ref.strip()
                if normalized == str(td["deliverable_ref"] or "").strip():
                    deliverable_status = "unchanged"
                    if acceptance_criteria is None and validation_plan is None:
                        return {**td, "deliverable_status": deliverable_status}
                else:
                    diff.update(deliverable_before=td["deliverable_ref"], deliverable_after=normalized)
                    self._conn.execute("UPDATE project_todos SET deliverable_ref = ? WHERE id = ?",
                                       (normalized, todo_id))
                    deliverable_status = "replaced"

            if acceptance_criteria is not None:
                new_crit = _norm_criteria(acceptance_criteria)
                if not new_crit:
                    raise StoreError("acceptance_criteria cannot be empty")
                old_owner = {c["text"] for c in td["acceptance_criteria"] if c["origin"] == "owner"}
                new_owner = {c["text"] for c in new_crit if c["origin"] == "owner"}
                removed_owner = sorted(old_owner - new_owner)
                if removed_owner and not stakeholder_authorized:
                    raise StoreError(
                        "cannot remove or weaken stakeholder requirement(s) without explicit "
                        "stakeholder authorization: " + "; ".join(removed_owner)
                    )
                if new_crit != td["acceptance_criteria"]:
                    new_cver += 1
                    diff["criteria_before"] = td["acceptance_criteria"]
                    diff["criteria_after"] = new_crit
                    self._conn.execute(
                        "UPDATE project_todos SET acceptance_criteria_json = ?, "
                        "criteria_version = ?, stale_reason = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(new_crit), new_cver, "criteria revised", now, int(todo_id)),
                    )
                    # Invalidate previously passed validations so fresh evidence is required.
                    self._conn.execute(
                        "UPDATE project_validations SET status = 'stale' "
                        "WHERE todo_id = ? AND status = 'passed'",
                        (int(todo_id),),
                    )

            if validation_plan is not None:
                parsed = _validate_plan_entries(validation_plan)
                plan_changed = parsed != td["validation_plan"]
                existing_by_cat = {v["category"]: v for v in td["validations"]}
                for vp in parsed:
                    prev = existing_by_cat.get(vp["category"])
                    if prev and prev["status"] in ("failed", "blocked") and vp["status"] == "not_applicable":
                        if not allow_downgrade_na:
                            raise StoreError(
                                f"cannot silently downgrade {prev['status']} category {vp['category']!r} "
                                "to not_applicable; requires explicit audited plan review"
                            )
                diff["validation_plan_updated"] = [vp["category"] for vp in parsed]
                for vp in parsed:
                    prev = existing_by_cat.get(vp["category"])
                    if prev:
                        next_st = vp["status"]
                        if next_st == "pending" and prev["status"] in ("passed", "failed", "blocked"):
                            # Preserve failed/blocked history; mark passed stale if method/condition changed
                            changed = (
                                new_cver != td["criteria_version"]
                                or vp["required_evidence"] != prev["required_evidence"]
                                or vp["journey_refs"] != prev["journey_refs"]
                                or vp["condition_text"] != prev["condition_text"]
                                or vp["method_text"] != prev["method_text"]
                                or vp["threshold_text"] != prev["threshold_text"]
                            )
                            next_st = "stale" if (prev["status"] == "passed" and changed) else prev["status"]
                        self._conn.execute(
                            "UPDATE project_validations SET condition_text = ?, method_text = ?, "
                            "required_evidence = ?, threshold_text = ?, journey_refs_json = ?, "
                            "status = ?, na_reason = ?, revision = ? WHERE id = ?",
                            (vp["condition_text"], vp["method_text"], vp["required_evidence"],
                             vp["threshold_text"], json.dumps(vp["journey_refs"]),
                             next_st, vp["na_reason"], new_rev, prev["id"]),
                        )
                    else:
                        self._conn.execute(
                            "INSERT INTO project_validations (project_id, cycle_id, todo_id, category, "
                            "condition_text, method_text, required_evidence, threshold_text, journey_refs_json, "
                            "status, na_reason, evidence_refs_json, revision) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?)",
                            (td["project_id"], td["cycle_id"], int(todo_id), vp["category"],
                             vp["condition_text"], vp["method_text"], vp["required_evidence"],
                             vp["threshold_text"], json.dumps(vp["journey_refs"]),
                             vp["status"], vp["na_reason"], new_rev),
                        )
                self._conn.execute(
                    "UPDATE project_todos SET validation_plan_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(parsed), now, int(todo_id)),
                )

            hist = list(td["review_history"])
            hist.append({"event": "plan_revised", "actor": actor, "rationale": rat,
                         "stakeholder_authorized": bool(stakeholder_authorized), "at": now})
            self._conn.execute(
                "UPDATE project_todos SET review_history_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(hist), now, int(todo_id)),
            )
            self._conn.execute(
                "UPDATE project_cycles SET revision = ?, updated_at = ? WHERE id = ?",
                (new_rev, now, td["cycle_id"]),
            )
            self._conn.execute(
                "INSERT INTO project_plan_revisions (project_id, cycle_id, revision, actor, "
                "rationale, diff_json, stakeholder_authorized, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (td["project_id"], td["cycle_id"], new_rev, actor, rat,
                 json.dumps(diff), 1 if stakeholder_authorized else 0, now),
            )
            if td["state"] == "accepted" and (plan_changed or new_cver != td["criteria_version"]
                                              or "deliverable_after" in diff):
                self.cycle_reopen_todos(td["cycle_id"], [td["key"]], rat, actor, _commit=False)
            self._conn.commit()
        result = self.todo_get(todo_id)
        if deliverable_status:
            result["deliverable_status"] = deliverable_status
        return result

    @_rolls_back
    def cycle_reopen_todos(self, cycle_id: int, todo_keys: list[str], reason: str,
                           actor: str = "manager", *, _commit=True) -> dict:
        """Reopen accepted TODO(s) and downstream dependents into remediation on integration change."""
        rat = str(reason or "").strip()
        if len(rat) < 6:
            raise StoreError("reopening accepted TODOs requires a reason")
        now = time.time()
        with self._lock:
            cyc = self.cycle_get(cycle_id)
            if cyc is None:
                raise StoreError("work cycle not found")
            by_key = {t["key"]: t for t in cyc["todos"]}
            targets = {k for k in todo_keys if k in by_key}
            if not targets:
                raise StoreError("no matching todo keys to reopen")
            roots = targets.copy()
            # Cascade to downstream dependents that were already accepted/verified
            changed = True
            while changed:
                changed = False
                for t in cyc["todos"]:
                    if t["key"] not in targets and any(d in targets for d in t["dependencies"]):
                        targets.add(t["key"])
                        changed = True
            for key in sorted(targets):
                t = by_key[key]
                if t["state"] == "cancelled":
                    continue
                hist = list(t["review_history"])
                hist.append({"event": "reopened", "actor": actor, "reason": rat, "at": now})
                next_state = "remediation" if t["state"] in ("accepted", "manager_review", "verification") else t["state"]
                if (key not in roots or targets.intersection(t["dependencies"])) and t["state"] in (
                        "ready", "queued", "in_progress"):
                    next_state = "pending"
                self._conn.execute(
                    "UPDATE project_todos SET state = ?, accepted_at = NULL, stale_reason = ?, "
                    "review_history_json = ?, updated_at = ? WHERE id = ?",
                    (next_state, rat, json.dumps(hist), now, t["id"]),
                )
                self._conn.execute(
                    "UPDATE project_validations SET status = 'stale' "
                    "WHERE todo_id = ? AND status = 'passed'",
                    (t["id"],),
                )
            # Invalidate any prior final_review since integrated state changed
            self._conn.execute(
                "UPDATE project_cycles SET status = 'remediation', final_review_json = NULL, "
                "updated_at = ? WHERE id = ?",
                (now, int(cycle_id)),
            )
            if _commit:
                self._conn.commit()
        return self.cycle_get(cycle_id)

    @_rolls_back
    def cycle_set_status(self, cycle_id: int, status: str) -> dict:
        if status not in CYCLE_STATES:
            raise StoreError(f"invalid cycle status {status!r}")
        now = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE project_cycles SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, int(cycle_id)),
            )
            self._conn.commit()
        return self.cycle_get(cycle_id)

    @_rolls_back
    def cycle_set_final_review(self, cycle_id: int, review_payload: dict,
                               cycle_status: str) -> dict:
        if cycle_status not in CYCLE_STATES:
            raise StoreError(f"invalid cycle status {cycle_status!r}")
        now = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE project_cycles SET final_review_json = ?, status = ?, "
                "finalized_at = ?, updated_at = ? WHERE id = ?",
                (json.dumps(review_payload), cycle_status,
                 now if cycle_status in ("submitted", "accepted") else None,
                 now, int(cycle_id)),
            )
            self._conn.commit()
        return self.cycle_get(cycle_id)

    @_rolls_back
    def cycle_mark_stakeholder_decision(self, project_id: int, decision: str,
                                        note: str = "") -> dict | None:
        cyc = self.cycle_latest(project_id)
        if cyc is None:
            return None
        now = time.time()
        with self._lock:
            if decision == "accept":
                self._conn.execute(
                    "UPDATE project_cycles SET status = 'accepted', "
                    "stakeholder_accepted_at = ?, updated_at = ? WHERE id = ?",
                    (now, now, cyc["id"]),
                )
            else:
                self._conn.execute(
                    "UPDATE project_cycles SET status = 'remediation', "
                    "final_review_json = NULL, updated_at = ? WHERE id = ?",
                    (now, cyc["id"]),
                )
                self._conn.execute(
                    "INSERT INTO project_plan_revisions (project_id, cycle_id, revision, "
                    "actor, rationale, diff_json, stakeholder_authorized, created_at) "
                    "VALUES (?, ?, ?, 'stakeholder', ?, ?, 1, ?)",
                    (int(project_id), cyc["id"], int(cyc["revision"]),
                     str(note or "stakeholder requested changes"),
                     json.dumps({"event": "stakeholder_changes_requested"}), now),
                )
            self._conn.commit()
        return self.cycle_get(cyc["id"])
