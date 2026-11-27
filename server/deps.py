"""Singleton app dependencies: store, sandbox manager, hub, engine."""
import time
import sandboxctl.manager as _manager_mod
from sandboxctl.manager import SandboxManager

from . import config
from .db import Store
from .vault import Vault

config.ensure_paths()

store = Store(config.DB_PATH)
manager = SandboxManager(
    image=config.SANDBOX_IMAGE,
    root=config.SANDBOX_ROOT,
    # gh #39: always-on -> 0 (reaper off); elastic -> SANDBOX_IDLE_S.
    idle_s=config.SANDBOX_MANAGER_IDLE_S,
    disk_floor_gb=config.DISK_FLOOR_GB,
    # gh #40: the reaper asks whether this user's agent is mid-turn.
    # The lambda resolves at call time; engine is constructed below.
    is_agent_active=lambda uid: engine.user_busy(uid),
    # gh #40 churn guard: a cron due inside the idle window keeps the
    # container up; crons_due takes a future horizon stamp (probed:
    # crons_due(now+120) sees a 60 s cron, crons_due(now) does not).
    cron_due_within=lambda uid, horizon: any(
        c["user_id"] == uid
        for c in store.crons_due(time.time() + horizon)),
)
from .bus import Hub          # noqa: E402  (after store/manager exist)
from .engine import Engine    # noqa: E402
hub = Hub()
vault = Vault(config.VAULT_PATH, legacy_owner=config.VAULT_LEGACY_OWNER)
engine = Engine(store=store, manager=manager, hub=hub, vault=vault)
