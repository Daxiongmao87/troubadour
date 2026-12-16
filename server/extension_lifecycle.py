"""Explicitly approved, isolated account tool trials and activation."""
import json

from agentcore.extension_sdk import inspect_package, package

from .extension_runtime import Denied, Lease, Suspended
from .work_cycle_engine import verify_ready_for_submit


def _review(store, uid, pid, digest):
    if type(pid) is not int or pid <= 0 or not store.project_get_for(uid, pid):
        raise Denied("Unknown project")
    cycle = store.cycle_latest(pid)
    if (not cycle or cycle["status"] != "accepted" or not cycle.get("stakeholder_accepted_at")
            or not verify_ready_for_submit(store, {"id": pid})[0]
            or cycle["final_review"].get("deliverable_state") != "sha256:" + digest
            or not any(t["state"] == "accepted" for t in cycle["todos"])):
        raise Denied("Need an accepted work cycle with final review of this exact digest")


class Lifecycle:
    def manage(self, uid, name, args, generation, gate):
        try:
            return self._manage(uid, name, args, generation, gate)
        except Suspended:
            return False, "EXTENSIONS_SUSPENDED"
        except (ValueError, RuntimeError, OSError):
            return False, "Package validation, review or isolated execution failed"

    def _manage(self, uid, name, args, generation, gate):
        state = self.status(uid)
        if state["safe"] or generation != state["generation"]:
            raise Suspended()
        if name == "extension.list":
            return True, json.dumps(self.inventory(uid))
        if name == "extension.rollback":
            digest = args["digest"]
            if not isinstance(digest, str) or not self.store.extension_was_enabled(uid, digest):
                raise Denied("No prior grant")
            data = self.store.extension_export(uid, digest)
        else:
            data = package(args["files"])
        meta = inspect_package(data, self.resource_caps)
        digest = meta["digest"]
        if meta["scope"] != "account" or meta["capabilities"] != ["tool"]:
            raise Denied("Only account tools are supported")
        if name == "extension.create":
            return True, json.dumps(meta)
        if (self._factory is None or not isinstance(args["value"], str)
                or not isinstance(args["expected"], str)):
            raise Denied("Worker or probe unavailable")
        if "project_id" in args:
            _review(self.store, uid, args["project_id"], digest)
        trial = name == "extension.test"
        if not trial and name not in ("extension.install", "extension.rollback"):
            raise Denied("Unknown action")
        effect = ("Test once only. No activation." if trial else
                  "Test and enable for all chats and background tasks, replacing any active version. "
                  "The tool can receive conversation data.")
        review = (f"Accepted project {args['project_id']}." if "project_id" in args
                  else "No managed project review attached.")
        purpose = (f"{effect} {review} Verify the source and limits before allowing "
                   f"{meta['id']} {meta['version']} SHA-256 {digest}. "
                   f"Resources {json.dumps(meta['resources'], sort_keys=True)}")
        if gate(name, "sensitive-write", meta, purpose) != "allow_once":
            return False, "One-time approval required"
        lease = Lease(uid, digest, generation)
        result = self._run_worker(uid, digest, lease, data, meta, args["value"])
        if result != args["expected"]:
            return False, "Isolated test did not match the expected result"
        if not trial:
            with self._lock:
                self._check(uid, digest, lease)
                if "project_id" in args:
                    _review(self.store, uid, args["project_id"], digest)
                self.store.extension_import(uid, data)
            self.grant(uid, digest, True, generation)
        return True, json.dumps({"digest": digest, "tested": True, "enabled": not trial})
