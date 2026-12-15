"""CLI entry point for Troubadour Remote Execution Node (`python3 -m troubadour_node`)."""
from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path

from .client import NodeDaemon, load_instance_config, node_version
from .service import install_service, uninstall_service


def install_signal_handlers(daemon: NodeDaemon, on_signal=None) -> None:
    """Install the node's SIGINT/SIGTERM handler (shared with tests/desktop/idle_panel.py)."""
    def _on_sig(_signum, _frame):
        daemon.trigger_local_interrupt("stopped by local user")
        daemon.stop()
        if on_signal is not None:
            on_signal()

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Troubadour Remote Execution Node")
    ap.add_argument("--config", type=Path, default=None, help="Path to instance.json")
    ap.add_argument("--name", default=None, help="Display name for this machine")
    ap.add_argument("--no-browser", action="store_true", help="Do not auto-open browser during pairing")
    ap.add_argument("--install-service", action="store_true", help="Install OS user startup service")
    ap.add_argument("--uninstall-service", action="store_true", help="Remove OS user startup service")
    ap.add_argument("--apply-update", action="store_true",
                    help="Apply a signed update while this node is stopped")
    args = ap.parse_args(argv)

    workdir = (args.config.parent if args.config else Path.cwd()).resolve()
    if args.install_service:
        dest = install_service(workdir)
        print(f"Installed startup service: {dest}")
        return 0
    if args.uninstall_service:
        ok = uninstall_service(workdir)
        print("Removed startup service." if ok else "No startup service found.")
        return 0

    cfg = load_instance_config(args.config)
    if args.apply_update or cfg.get("update_key"):
        from .keystore import NodeKeystore
        from .updates import apply_release, launch_active
        store = NodeKeystore()
        if args.apply_update:
            installed = apply_release(store, cfg)
            print(f"Verified node {installed}. Start the node with the original launcher.")
            return 0
        options = ["--name", args.name] if args.name else []
        if args.no_browser:
            options.append("--no-browser")
        launch_active(store, cfg, options)
    daemon = NodeDaemon(
        server_url=cfg["server_url"],
        name=args.name,
        tls_verify=bool(cfg.get("tls_verify", True)),
        version=node_version(cfg),
    )

    if cfg.get("update_key"):
        daemon.update_config = cfg
        daemon.launch_options = options
        daemon.loaded_digest = daemon._installed_digest()

    def _on_sig(_signum, _frame):
        daemon.trigger_local_interrupt("stopped by local user")
        daemon.stop()

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)
    install_signal_handlers(daemon)


    daemon.ensure_enrolled(open_browser=not args.no_browser)
    if os.environ.get("TROUBADOUR_DESKTOP_PANEL") == "1":
        from .panel import run_panel
        run_panel(daemon)
    else:
        daemon.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
