"""gh #46 regression: skills filesystem-as-truth + UI + guardrails.

The skills foundation shipped unwired: skills.scan() had zero callers
(agent-authored SKILL.md never reaches the catalog), no Settings UI,
no enable toggle path, POST interpolates description into front matter
unescaped (a description carrying "\\n---\\n" smuggles keys), read_skill
returns the body unbounded, and DELETE unlinks the DB row but not the
directory (so any sync resurrects it).

Checks:
 1. sync registers a hand-placed SKILL.md (scan has callers).
 2. sync preserves `enabled` across re-sync (toggle survives).
 3. sync drops rows whose directory is gone.
 4. POST escapes description: newlines stripped, no smuggled
    front-matter keys in the written file.
 5. read_skill caps the body (~32 KB) with a truncation notice.
 6. GET /api/skills returns every skill incl. disabled, with
    `enabled` flags (UI list source).
 7. PUT /api/skills/{id} {enabled:false} persists; catalog (prompt)
    excludes it; re-enabling restores it.
 8. DELETE removes the on-disk directory: a following sync does not
    resurrect the row.
 9. agent-authored file (fs.write-shaped drop under the skills dir)
    appears after a sync without any POST.
10. POST skill_id keeps sanitizing (regression of existing guard).

Runs GPU-free: temp SANDBOX_ROOT doubles as the skills dir (scan's
root is <sandbox_root>/<uid>/config/.troubadour/skills), temp DB, no
docker, no LLM. HTTP layer via the booted server; unit layer
in-process on the same DB file (same idiom as tests/test_proactive_ui).
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "8941")
BASE = f"http://127.0.0.1:{PORT}"
EMAIL = "skills46@test.dev"
PASSWORD = "pw-skills-46"

bad: list[str] = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")
    if not ok:
        bad.append(name)


def boot_server(tmp: Path):
    env = dict(os.environ,
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1",
               TROUBADOUR_NIGHTLY_ENABLED="false")
    srv = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app",
         "--port", PORT, "--log-level", "warning"],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(200):
        try:
            if requests.get(f"{BASE}/", timeout=1).status_code < 500:
                return srv, env
        except requests.ConnectionError:
            time.sleep(0.25)
            continue
        return srv, env
    raise RuntimeError("server did not boot")


def drop_skill(root: Path, uid, sid, desc, body="do the thing"):
    d = root / str(uid) / "config" / ".troubadour" / "skills" / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {sid}\ndescription: {desc}\n---\n{body}\n")
    return d


def main():
    tmp = Path(tempfile.mkdtemp(prefix="tb46sk-"))
    srv, env = boot_server(tmp)
    db_path = tmp / "d.db"
    sand = tmp / "sand"
    try:
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": EMAIL, "password": PASSWORD},
                   timeout=10)
        check("register", r.status_code == 201, r.text[:80])

        sys.path.insert(0, str(ROOT))
        os.environ.update({k: env[k] for k in env
                           if k.startswith("TROUBADOUR_")})
        os.environ["TROUBADOUR_DB_PATH"] = str(db_path)
        from agentcore import prompts, skills as skills_mod, tools
        from server import db as dbmod
        store = dbmod.Store(str(db_path))
        con = sqlite3.connect(str(db_path))
        uid = con.execute("SELECT id FROM users WHERE email=?",
                          (EMAIL,)).fetchone()[0]
        con.close()

        sync = getattr(skills_mod, "sync", None)

        # 1: hand-placed file reaches the catalog through sync
        drop_skill(sand, uid, "hand-placed", "desc one")
        if sync is None:
            check("1 sync() has callers (scan wired)", False,
                  "agentcore.skills.sync missing: scan is still dead "
                  "code")
        else:
            sync(store, str(sand), uid)
            ids = [x["skill_id"] for x in store.skills_list(uid)]
            check("1 sync() has callers (scan wired)",
                  "hand-placed" in ids, str(ids))

        if sync is not None:
            # 2: enabled survives re-sync
            try:
                store.skills_set_enabled(uid, "hand-placed", False)
                sync(store, str(sand), uid)
                ids = [x["skill_id"] for x in store.skills_list(uid)]
                check("2 re-sync keeps disabled", "hand-placed" not in ids)
                store.skills_set_enabled(uid, "hand-placed", True)
                sync(store, str(sand), uid)
                ids = [x["skill_id"] for x in store.skills_list(uid)]
                check("2 re-sync keeps enabled", "hand-placed" in ids)
            except AttributeError:
                check("2 re-sync keeps disabled", False,
                      "store.skills_set_enabled missing")

            # 3: vanished directory drops the row
            shutil.rmtree(sand / str(uid) / "config" / ".troubadour"
                          / "skills" / "hand-placed")
            sync(store, str(sand), uid)
            ids = [x["skill_id"] for x in store.skills_list(uid)]
            check("3 vanished dir drops row", "hand-placed" not in ids,
                  str(ids))

        # 4: POST front-matter escape
        r = s.post(f"{BASE}/api/skills", json={
            "skill_id": "smuggle", "description": "a\nowner: evil\n---",
            "body": "b"}, timeout=10)
        md = (sand / str(uid) / "config" / ".troubadour" / "skills"
              / "smuggle" / "SKILL.md")
        if r.status_code != 200 or not md.is_file():
            check("4 POST escapes description", False,
                  f"post={r.status_code}")
        else:
            text = md.read_text()
            fm = text.split("---")[1] if text.startswith("---") else ""
            keys = {ln.split(":")[0].strip() for ln in fm.splitlines()
                    if ln.strip()}
            check("4 POST escapes description",
                  keys <= {"name", "description"},
                  repr(fm[:120]))

        # 5: read_skill body cap
        sid = "bigskill"
        d = sand / str(uid) / "config" / ".troubadour" / "skills" / sid
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {sid}\ndescription: big\n---\n"
            + ("x" * 70) * 700)   # ~49 KB body
        cfg = {"sandbox_root": str(sand)}
        ok5, out5 = tools.execute(uid, "read_skill", {"skill_id": sid},
                                  store, None, cfg, 0)
        check("5 read_skill caps body",
              ok5 and len(out5) <= 40000
              and "truncat" in out5.lower(), f"len={len(out5)}")

        # 6/7: HTTP list shows disabled; PUT toggle; prompt catalog
        drop_skill(sand, uid, "toggly", "toggle me")
        if sync is not None:
            sync(store, str(sand), uid)
        g = s.get(f"{BASE}/api/skills", timeout=10)
        rows = g.json() if g.status_code == 200 else []
        has = any(x.get("skill_id") == "toggly" for x in rows) \
            if isinstance(rows, list) else False
        check("6 GET lists all with enabled", has and all(
            "enabled" in x for x in rows), json.dumps(rows)[:120])
        p = s.put(f"{BASE}/api/skills/toggly",
                  json={"enabled": False}, timeout=10)
        if p.status_code != 200:
            check("7 PUT toggle persists", False,
                  f"put={p.status_code} {p.text[:60]}")
        else:
            rows = s.get(f"{BASE}/api/skills", timeout=10).json()
            row = next((x for x in rows
                        if x.get("skill_id") == "toggly"), {})
            cat = prompts.system(uid, store)
            check("7 PUT toggle persists",
                  row.get("enabled") in (False, 0)
                  and "toggly" not in cat)
            s.put(f"{BASE}/api/skills/toggly", json={"enabled": True},
                  timeout=10)
            cat = prompts.system(uid, store)
            check("7 re-enable returns to catalog", "toggly" in cat)

        # 8: DELETE unlinks the directory (no resurrection)
        drop_skill(sand, uid, "gone-soon", "bye")
        if sync is not None:
            sync(store, str(sand), uid)
        dd = sand / str(uid) / "config" / ".troubadour" / "skills" \
            / "gone-soon"
        dl = s.delete(f"{BASE}/api/skills/gone-soon", timeout=10)
        dir_gone = not dd.exists()
        if sync is not None:
            sync(store, str(sand), uid)
        ids = [x["skill_id"] for x in store.skills_list(uid)]
        check("8 DELETE unlinks dir (no resurrection)",
              dl.status_code == 200 and dir_gone
              and "gone-soon" not in ids,
              f"del={dl.status_code} dir_exists={not dir_gone}")

        # 9: agent-style drop needs no POST to reach GET
        drop_skill(sand, uid, "agent-made", "written by fs.write")
        g = s.get(f"{BASE}/api/skills", timeout=10)
        rows = g.json() if g.status_code == 200 else []
        check("9 GET syncs agent-authored", any(
            x.get("skill_id") == "agent-made" for x in rows
        ) if isinstance(rows, list) else False, json.dumps(rows)[:120])

        # 6b: GET one returns the body for the UI view button
        o = s.get(f"{BASE}/api/skills/toggly", timeout=10)
        orow = o.json() if o.status_code == 200 else {}
        check("6b GET one returns body",
              o.status_code == 200 and "do the thing" in str(
                  orow.get("body", ""))
              and "name:" not in str(orow.get("body", "")),
              f"get={o.status_code}")

        # 10: skill_id sanitizing stays (regression of the old guard)
        r = s.post(f"{BASE}/api/skills",
                   json={"skill_id": "a/../../b", "description": "d",
                         "body": "x"}, timeout=10)
        check("10 skill_id still sanitized", r.status_code == 400,
              f"post={r.status_code}")
    finally:
        srv.terminate()
        srv.wait(timeout=10)
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"TOTAL FAIL {len(bad)}" + (f" -> {bad}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
