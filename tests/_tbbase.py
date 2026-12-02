"""Where a TB_BASE suite is allowed to point (audit H-1).

Suites that drive an already-running server used to default to the live
:8123 service. Each run registers throwaway accounts there, and in the
default always-on mode every account gets a real sandbox container: the
live host ended up with 930 accounts and 912 running containers, nearly
all of them test leftovers. These suites now REFUSE to start without an
explicit target. A private server is one command::

    T=$(mktemp -d); mkdir $T/bin; printf '#!/bin/sh\nexit 0\n' > $T/bin/docker
    chmod +x $T/bin/docker
    PATH=$T/bin:$PATH TROUBADOUR_PORT=8201 TROUBADOUR_DB_PATH=$T/d.db \
      TROUBADOUR_SANDBOX_ROOT=$T/sand TROUBADOUR_SANDBOX_MODE=elastic \
      TROUBADOUR_CRON_ENABLED=false TROUBADOUR_NIGHTLY_ENABLED=false \
      python3 -m server.main &
    TB_BASE=http://127.0.0.1:8201 python3 tests/chat_mgmt.py

Running against the live service on purpose is still possible:
``TB_BASE=http://127.0.0.1:8123 TB_ALLOW_LIVE=1``.
"""
from __future__ import annotations

import os
import sys

LIVE = "http://127.0.0.1:8123"


def base() -> str:
    """The server under test, or exit(2) with instructions."""
    target = os.environ.get("TB_BASE", "").rstrip("/")
    if not target:
        sys.exit("TB_BASE is not set. This suite registers accounts on the "
                 "server it drives; point it at a throwaway server (see "
                 "tests/_tbbase.py), or set TB_BASE=%s TB_ALLOW_LIVE=1 to "
                 "hit the live service on purpose." % LIVE)
    if target in (LIVE, "http://localhost:8123") \
            and os.environ.get("TB_ALLOW_LIVE") != "1":
        sys.exit("TB_BASE points at the live service; set TB_ALLOW_LIVE=1 "
                 "if that is really what you mean (it creates accounts and "
                 "sandbox containers there).")
    return target
