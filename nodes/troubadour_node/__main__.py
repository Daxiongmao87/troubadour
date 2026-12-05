"""CLI entry point for Troubadour Remote Execution Node (`python3 -m troubadour_node`)."""
from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

from .client import NodeDaemon, load_instance_config, node_version
from .service import install_service, uninstall_service


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Troubadour Remote Execution Node")
    ap.add_argument("--config", type=Path, default=None, help="Path to instance.json")
    ap.add_argument("--name", default=None, help="Display name for this machine")
    ap.add_argument("--no-browser", action="store_true", help="Do not auto-open browser during pairing")
    ap.add_argument("--install-service", action="store_true", help="Install OS user startup service")
    ap.add_argument("--uninstall-service", action="store_true", help="Remove OS user startup service")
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
    daemon = NodeDaemon(
        server_url=cfg["server_url"],
        name=args.name,
        tls_verify=bool(cfg.get("tls_verify", True)),
        version=node_version(cfg),
    )

    def _on_sig(_signum, _frame):
        daemon.trigger_local_interrupt("stopped by local user")
        daemon.stop()

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)

    daemon.ensure_enrolled(open_browser=not args.no_browser)
    daemon.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
