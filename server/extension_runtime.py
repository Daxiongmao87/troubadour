"""One trusted extension dispatcher per server. No package imports or tool routes."""

import json
import threading
from dataclasses import dataclass

from agentcore.extension_sdk import PackageError, inspect_package

from . import config


class Denied(RuntimeError):
    """The trusted caller did not authorize this exact invocation."""


class Suspended(Denied):
    """An administrative or account override invalidated the request."""


@dataclass(frozen=True)
class Lease:
    user_id: int
    digest: str
    generation: int


class Runtime:
    def __init__(self, store, worker_factory, authorize, resource_caps=None):
        self.store = store
        self._factory = worker_factory
        self._authorize = authorize
        self.resource_caps = resource_caps
        self._lock = threading.RLock()
        self._active = {}
        self._retained = set()
        self._changing = set()

    def status(self, uid):
        with self._lock:
            safe, generation = self.store.extension_state(uid)
            return {
                "safe": safe or config.EXTENSIONS_DISABLED,
                "generation": generation,
                "admin": config.EXTENSIONS_DISABLED,
                "active": len(self._active.get(uid, ())),
            }

    def set_safe(self, uid, enabled, *, expected=None):
        with self._lock:
            if uid in self._changing:
                raise Suspended("Extension transition in progress. Check status again.")
            self._changing.add(uid)
        try:
            return self._change(uid, enabled, expected)
        finally:
            with self._lock:
                self._changing.discard(uid)

    def _change(self, uid, enabled, expected):
        if type(enabled) is not bool:
            raise ValueError("Expected a boolean")
        with self._lock:
            if expected is not None and self.status(uid)["generation"] != expected:
                raise Suspended("Extension status changed. Check the current setting.")
            if not enabled and (config.EXTENSIONS_DISABLED or self._active.get(uid)):
                raise Suspended(
                    "Cannot resume during suspension or administrative recovery"
                )
            self.store.extension_set_safe(uid, enabled)
            active = list(self._active.get(uid, ())) if enabled else []
        # Release the lock so other accounts can continue and late completions
        # can observe the generation change while cancellation is in progress.
        self._cancel(active)
        return self.status(uid)

    @staticmethod
    def _pending_removal(worker):
        check = getattr(worker, "has_pending_removal", None)
        return bool(check()) if callable(check) else False

    def _drop_active(self, uid, worker):
        bucket = self._active.get(uid)
        if bucket is None:
            return
        bucket.pop(worker, None)
        if not bucket:
            self._active.pop(uid, None)

    def _forget_settled(self, worker):
        with self._lock:
            if worker not in self._retained or self._pending_removal(worker):
                return
            self._retained.discard(worker)
            for uid in list(self._active):
                if worker in self._active[uid]:
                    self._drop_active(uid, worker)

    def _cancel(self, active):
        failures = []
        for worker in active:
            try:
                worker.cancel()
            except Exception as exc:  # noqa: BLE001 - still attempt to cancel every worker
                failures.append(exc)
            else:
                self._forget_settled(worker)
        if failures:
            raise Suspended("Worker cancellation unconfirmed") from failures[0]

    def lease(self, uid, digest):
        with self._lock:
            state = self.status(uid)
            if state["safe"]:
                raise Suspended("EXTENSIONS_SUSPENDED")
            if self.store.extension_export(uid, digest) is None:
                raise Denied("Unknown package")
            return Lease(uid, digest, state["generation"])

    def _check(self, uid, digest, lease):
        if lease.user_id != uid or lease.digest != digest:
            raise Denied("Lease identity mismatch")
        state = self.status(uid)
        if state["safe"] or state["generation"] != lease.generation:
            raise Suspended("EXTENSIONS_SUSPENDED")

    def invoke(self, uid, digest, lease, value):
        self._check(uid, digest, lease)
        data = self.store.extension_export(uid, digest)
        if data is None:
            raise Denied("Unknown package")
        try:
            meta = inspect_package(data, self.resource_caps)
        except PackageError as exc:
            raise Denied(str(exc)) from None
        if meta["scope"] != "account" or meta["capabilities"] != ["tool"]:
            raise Denied("Unsupported scope or capability")
        # Approval may block. The next critical section rechecks the lease.
        if self._authorize(lease, "tool") is not True:
            raise Denied("Approval required")
        return self._run_worker(uid, digest, lease, data, meta, value)

    def _run_worker(self, uid, digest, lease, data, meta, value):
        with self._lock:
            self._check(uid, digest, lease)
            worker = self._factory()
            self._active.setdefault(uid, {})[worker] = lease
        try:
            result = worker.run(json.loads(data), meta, value)
        finally:
            with self._lock:
                if self._pending_removal(worker):
                    # The run is over but the container is still recorded: keep
                    # the worker registered so cancellation retries its removal
                    # and status reports it as active until confirmed.
                    self._retained.add(worker)
                else:
                    self._retained.discard(worker)
                    self._drop_active(uid, worker)
                self._check(uid, digest, lease)
        return result
