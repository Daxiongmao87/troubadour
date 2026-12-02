#!/bin/sh
# Start Troubadour on the LAN-exposed bind/port (defaults 0.0.0.0:8123).
cd "$(dirname "$0")/.." || exit 1
exec python3 -m server.main
