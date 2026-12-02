"""Sandbox control layer for Troubadour.

Exposes :class:`~sandboxctl.manager.SandboxManager` (per-account Docker
container lifecycle, exec, port map, idle reaping, takeover).

The public surface is small on purpose: the server talks to a container
only through SandboxManager; the agent drives the desktop by running
xdotool/scrot commands through its ``run``/``exec_detached``.
"""

from .manager import SandboxError, SandboxInfo, SandboxManager

__all__ = [
    "SandboxManager",
    "SandboxInfo",
    "SandboxError",
]
