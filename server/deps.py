"""Singleton app dependencies: store, sandbox manager, hub, engine."""
import time
from sandboxctl.desktop_sessions import DesktopSessionBroker
from sandboxctl.manager import SandboxManager

from . import config
from .db import Store
from .extension_broker import configured_broker
from .vault import Vault

config.ensure_paths()

store = Store(config.DB_PATH)
extension_broker = configured_broker(store)
manager = SandboxManager(
    image=config.SANDBOX_IMAGE,
    root=config.SANDBOX_ROOT,
    # gh #39: always-on -> 0 (reaper off); elastic -> SANDBOX_IDLE_S.
    idle_s=config.SANDBOX_MANAGER_IDLE_S,
    disk_floor_gb=config.DISK_FLOOR_GB,
    # gh #40: the reaper asks whether this user's agent is mid-turn.
    # The lambda resolves at call time; engine is constructed below.
    is_agent_active=lambda uid: engine.user_busy(uid) or (
        getattr(engine, "triggers", None) is not None and store.listener_active(uid)),
    # gh #40 churn guard: a cron due inside the idle window keeps the
    # container up; crons_due takes a future horizon stamp (probed:
    # crons_due(now+120) sees a 60 s cron, crons_due(now) does not).
    cron_due_within=lambda uid, horizon: any(
        c["user_id"] == uid
        for c in store.crons_due(time.time() + horizon)),
    runtime=config.SANDBOX_RUNTIME,
    dns=config.SANDBOX_DNS,
    allow_vpn=config.SANDBOX_ALLOW_VPN,
    icc=config.SANDBOX_ICC,
    memory=config.SANDBOX_MEMORY,
    cpus=config.SANDBOX_CPUS,
    pids_limit=config.SANDBOX_PIDS,
    shm_size=config.SANDBOX_SHM,
    cpu_shares=config.SANDBOX_CPU_SHARES,
    ram_reserve_gb=config.SANDBOX_RAM_RESERVE_GB,
)
from .bus import Hub          # noqa: E402  (after store/manager exist)
from .engine import Engine    # noqa: E402
from .node_broker import NodeBroker  # noqa: E402
desktop_broker = DesktopSessionBroker(
    idle_s=config.DESKTOP_IDLE_S,
    lease_s=config.DESKTOP_LEASE_S,
)
manager.desktop_broker = desktop_broker
node_broker = NodeBroker(store=store)
hub = Hub()
vault = Vault(config.VAULT_PATH, legacy_owner=config.VAULT_LEGACY_OWNER)
engine = Engine(store=store, manager=manager, hub=hub, vault=vault)
engine.extension_broker = extension_broker
