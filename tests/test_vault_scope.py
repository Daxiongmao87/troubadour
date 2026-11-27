"""The secret vault is per account (reliability audit S-1).

Mechanism pinned: server/vault.py kept ONE flat name -> secret map for
the whole host. Accounts are this product's only security boundary, yet
any signed-in account could list, overwrite and delete every other
account's secrets -- and its agent's ``secret.exec`` could pipe another
account's token to a command by guessing the name. The vault is now
``{user_id: {name: entry}}``:

  * list/get/has/add/delete take the account id and never cross it;
  * the same name in two accounts is two secrets;
  * a write is read-modify-write under a lock, so concurrent adds by
    different accounts both land (the flat file lost one);
  * a pre-scope flat file is kept, never served: it migrates to the
    account named by ``legacy_owner`` when given, else it sits under
    the reserved ``"legacy"`` key that no account id can equal;
  * the secret.exec tool resolves the name inside ITS account only;
  * the file stays 0600 and writes stay atomic.

Script-style like the other tests/: PASS/FAIL per check, non-zero exit
on any FAIL. In-process: temp files, no server.
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import threading
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP0 = tempfile.mkdtemp(prefix="tbvs-app-", dir=os.environ.get("TMPDIR"))
os.environ.update(TROUBADOUR_DB_PATH=TMP0 + "/d.db",
                  TROUBADOUR_SANDBOX_ROOT=TMP0 + "/sand",
                  TROUBADOUR_SANDBOX_MODE="elastic",
                  TROUBADOUR_CRON_ENABLED="false",
                  TROUBADOUR_NIGHTLY_ENABLED="false")
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from agentcore import tools  # noqa: E402
from server.app import app  # noqa: E402
from server.vault import Vault  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


tmp = Path(tempfile.mkdtemp(prefix="tbvs-", dir=os.environ.get("TMPDIR")))
path = tmp / "vault.json"
v = Vault(str(path))

v.add(1, "gh_token", "alice-secret")
check("owner reads its own secret", v.get_value(1, "gh_token")
      == "alice-secret")
check("another account cannot read it", v.get_value(2, "gh_token") is None)
check("another account does not see it exists", not v.has(2, "gh_token"))
check("another account's list is empty", v.list_meta(2) == [],
      str(v.list_meta(2)))
check("another account cannot delete it", v.delete(2, "gh_token") is False)
check("the secret survived that delete", v.has(1, "gh_token"))

v.add(2, "gh_token", "bob-secret")
check("same name, two accounts: owner's value untouched",
      v.get_value(1, "gh_token") == "alice-secret")
check("same name, two accounts: second value is its own",
      v.get_value(2, "gh_token") == "bob-secret")
check("list_meta carries names, never values",
      "secret" not in json.dumps(v.list_meta(1)), str(v.list_meta(1)))
check("delete is scoped: removes only the caller's",
      v.delete(1, "gh_token") and v.get_value(2, "gh_token")
      == "bob-secret")

# concurrency: 40 threads, 4 accounts, distinct names -> all 40 land
v2 = Vault(str(tmp / "race.json"))


def writer(i: int) -> None:
    v2.add(i % 4, f"n{i}", f"v{i}")


ts = [threading.Thread(target=writer, args=(i,)) for i in range(40)]
for t in ts:
    t.start()
for t in ts:
    t.join()
landed = sum(len(v2.list_meta(a)) for a in range(4))
check("concurrent adds all land (no lost update)", landed == 40,
      f"{landed}/40")

mode = stat.S_IMODE(os.stat(v2.path).st_mode)
check("vault file stays 0600", mode == 0o600, oct(mode))

# legacy flat file: never served to a stranger, migrates on request
flat = {"old_token": {"value": "legacy-secret", "created_at": 5}}
lp = tmp / "legacy.json"
lp.write_text(json.dumps(flat))
vl = Vault(str(lp))
check("legacy secret is not served to any account",
      all(vl.get_value(a, "old_token") is None for a in (1, 2, 27)))
check("legacy secret is preserved on disk",
      "legacy-secret" in lp.read_text())
vl.add(3, "fresh", "f")
check("legacy secret survives a later write",
      "legacy-secret" in lp.read_text())
lp2 = tmp / "legacy2.json"
lp2.write_text(json.dumps(flat))
vm = Vault(str(lp2), legacy_owner=27)
check("legacy_owner adopts the flat file",
      vm.get_value(27, "old_token") == "legacy-secret")
check("legacy_owner adoption is not visible to others",
      vm.get_value(1, "old_token") is None)

# the agent tool resolves inside its own account only
vt = Vault(str(tmp / "tool.json"))
vt.add(1, "tok", "alice-only")
runs: list[tuple] = []


class Box:
    def run(self, uid, cmd, stdin=None, secrets=None):
        runs.append((uid, cmd, stdin))
        return {"rc": 0, "out": "ok", "err": ""}


ok1, out1 = tools.execute(1, "secret.exec", {"id": "tok", "cmd": "echo"},
                          None, Box(), {"_vault": vt}, 1)
check("tool: the owning account runs the secret", ok1 and len(runs) == 1,
      out1)
ok2, out2 = tools.execute(2, "secret.exec", {"id": "tok", "cmd": "echo"},
                          None, Box(), {"_vault": vt}, 2)
check("tool: another account is told 'unknown secret'",
      (not ok2) and "unknown secret" in out2, out2)
check("tool: the other account's command never ran", len(runs) == 1,
      str(runs))

# the HTTP surface is keyed by the signed-in account too
ca = TestClient(app, raise_server_exceptions=False)
cb = TestClient(app, raise_server_exceptions=False)
ca.post("/api/register", json={"email": "va@t.co", "password": "secret1"})
cb.post("/api/register", json={"email": "vb@t.co", "password": "secret1"})
r = ca.post("/api/vault", json={"name": "gh_token", "value": "A-VALUE"})
check("API: account A stores a secret", r.status_code == 201, r.text)
r = cb.get("/api/vault")
check("API: account B lists nothing of A's",
      r.status_code == 200 and r.json()["names"] == [], r.text)
r = cb.put("/api/vault/gh_token", json={"value": "B-OVERWRITE"})
check("API: account B cannot rotate A's secret", r.status_code == 404,
      f"{r.status_code} {r.text}")
r = cb.delete("/api/vault/gh_token")
check("API: account B cannot delete A's secret", r.status_code == 404,
      f"{r.status_code} {r.text}")
r = cb.post("/api/vault", json={"name": "gh_token", "value": "B-VALUE"})
check("API: account B may reuse the name for its own secret",
      r.status_code == 201, f"{r.status_code} {r.text}")
r = ca.get("/api/vault")
check("API: A's list is still exactly its own secret",
      [n["name"] for n in r.json()["names"]] == ["gh_token"], r.text)

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
