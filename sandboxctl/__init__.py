"""Sandbox control layer for Troubadour.

Exposes :class:`~sandboxctl.manager.SandboxManager` (per-account Docker
container lifecycle, exec, port map, idle reaping, takeover) and
:class:`~sandboxctl.cdp.CdpPage` (a dependency-free CDP client over the
`websockets` library that drives chromium running inside a sandbox).

The public surface is small on purpose: the server talks to a container
only through SandboxManager and to chromium only through CdpPage.
"""

from .cdp import CdpError, CdpPage
from .manager import SandboxError, SandboxInfo, SandboxManager

__all__ = [
    "SandboxManager",
    "SandboxInfo",
    "SandboxError",
    "CdpPage",
    "CdpError",
]
