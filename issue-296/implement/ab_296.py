"""#296 measured evidence: the issue's own A/B, re-run live against a node.

Boots the real FastAPI server in-process, connects the real zero-dependency node
daemon over /ws/nodes, and runs the commands from the issue's "Measured evidence"
section with the agent's own tool (node.exec), then the over-ceiling call, a
genuine hang, and the audit trail. The issue recorded, on origin/main f3f2be3:

    params {"cmd": "date +%s > /tmp/t0; sleep 20; echo OK20; date +%s", "timeout": 120}
      -> ok=True  {"rc": 0, "output": "OK20\\n1797209393\\n"}
    params {"cmd": "sleep 45; echo OK45", "timeout": 120}
      -> ok=False  remote node operation 'shell' timed out

Usage: /tmp/venv/bin/python3 ab_296.py [SHOT_DIR]
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("TROUBADOUR_ENV_FILE", "")
_TMP = tempfile.mkdtemp(prefix="tb296ab-")
os.environ.setdefault("TROUBADOUR_DB_PATH", f"{_TMP}/d.db")
os.environ.setdefault("TROUBADOUR_SANDBOX_ROOT", f"{_TMP}/sand")
os.environ.setdefault("TROUBADOUR_UPLOAD_ROOT", f"{_TMP}/up")
os.environ.setdefault("TROUBADOUR_SEARCH", "off")
os.environ.setdefault("TROUBADOUR_CRON_ENABLED", "false")
os.environ.setdefault("TROUBADOUR_NIGHTLY_ENABLED", "false")
os.environ.setdefault("TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS", "127.0.0.1,localhost")
os.environ.setdefault("TROUBADOUR_NODE_FILE_KEYSTORE", "1")

# The checkout to measure: the worktree by default, /tmp/maincheck for main.
ROOT = Path(os.environ.get("TB_ROOT",
                           "/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-296"))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "nodes"))
sys.path.insert(0, "/tmp")            # playwright venv site-packages live elsewhere

from server import deps  # noqa: E402
from agentcore import exec_env, tools  # noqa: E402
from troubadour_node.client import NodeDaemon  # noqa: E402
from troubadour_node.keystore import NodeKeystore  # noqa: E402

SHOT_DIR = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/tb296-shots")
SHOT_DIR.mkdir(parents=True, exist_ok=True)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main() -> int:
    import uvicorn
    from server import app as app_mod

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    uid = deps.store.create_user(f"ab296_{int(time.time())}@example.test", "secret-ab-296")
    st = deps.store.node_enroll_start("dev-ab296", "astral-forge", "linux", "x86_64",
                                      capabilities={"sysinfo": True})
    deps.store.node_enroll_approve(uid, st["user_code"])
    polled = deps.store.node_enroll_poll(st["enroll_id"], "dev-ab296")
    nid = polled["node_id"]
    deps.store.node_update(uid, nid, {"permissions": {
        "sysinfo": True, "fs_read": True, "fs_write": True, "file_transfer": True,
        "shell_readonly": True, "shell": True, "allowed_paths": [_TMP]}})

    server = uvicorn.Server(uvicorn.Config(app_mod.create_app(), host="127.0.0.1",
                                           port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.05)

    ks = NodeKeystore(state_dir=Path(_TMP) / "ks", use_os_keyring=False)
    ks.save_token(base, polled["device_token"], nid, polled["expires_at"])
    daemon = NodeDaemon(server_url=base, name="astral-forge", keystore=ks,
                        tls_verify=False, heartbeat_s=2.0)
    threading.Thread(target=daemon.run_forever, daemon=True).start()
    cfg = {"_node_broker": deps.node_broker}
    try:
        assert daemon.connected_event.wait(timeout=20.0), "node daemon never connected"
        time.sleep(1.0)

        def run(params: dict | None = None, op: str = "shell"):
            t0 = time.monotonic()
            ok, msg = tools.execute(uid, "node.exec",
                                    {"node_id": nid, "op": op, "params": params or {}},
                                    deps.store, None, cfg, 0)
            return ok, msg, time.monotonic() - t0

        print(f"connected node {nid} ({base}) over /ws/nodes; the agent's tool is node.exec\n")
        print("== the issue's A/B: same node, same op, only the sleep differs, both ask 120 s")
        for params in (
            {"cmd": "date +%s > /tmp/t0; sleep 20; echo OK20; date +%s", "timeout": 120},
            {"cmd": "sleep 45; echo OK45", "timeout": 120},
        ):
            ok, msg, el = run(params)
            print(f'params {json.dumps(params)}')
            print(f"  -> ok={ok}  [{el:.1f}s] {msg[:200]}\n")

        print("== criterion 2: asking for more than policy allows, told at the moment of the call")
        ok, msg, el = run({"cmd": "echo hi", "timeout": 900})
        print(f'params {json.dumps({"cmd": "echo hi", "timeout": 900})}')
        print(f"  -> ok={ok}  [{el:.1f}s] {msg}\n")

        print("== criterion 3: nothing declared, fast ops unchanged")
        for op in ("sysinfo", "shell"):
            params = {} if op == "sysinfo" else {"cmd": "echo unchanged-default"}
            ok, msg, el = run(params, op)
            print(f"op {op} {json.dumps(params)}\n  -> ok={ok}  [{el:.1f}s] {msg[:120]}\n")

        print("== criterion 4 + 6: a command that genuinely hangs, and one that backgrounds work")
        for params in ({"cmd": "sleep 40", "timeout": 3},
                       {"cmd": "sleep 40 & echo backgrounded; wait", "timeout": 3}):
            ok, msg, el = run(params)
            print(f"params {json.dumps(params)}")
            print(f"  -> ok={ok}  [{el:.1f}s] {msg}\n")

        print("== criterion 5: the limit is discoverable through env.list")
        ok, msg = exec_env.execute("env.list", {}, uid, deps.store, None, cfg)
        node_env = next(e for e in json.loads(msg) if e.get("node_id") == nid)
        print(json.dumps({"timeouts": node_env.get("timeouts"),
                          "timeout_caps": {k: v for k, v in node_env["capabilities"].items()
                                           if "timeout" in k}}, indent=2) + "\n")

        print("== the audit trail keeps every one of those verdicts (Settings -> Nodes)")
        for row in deps.store.node_audit_list(uid, nid, limit=12):
            if row["action"] in ("shell", "sysinfo"):
                print(f"  {row['action']:<8} ok={bool(row['ok'])}  {row['detail'][:120]}")

        # The Settings -> Nodes surface, unchanged, with a live node and the new
        # ceiling in the tool-facing payload: proof the UI is not affected.
        cookie = deps.store.new_session(uid)
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            ctx = br.new_context(viewport={"width": 1280, "height": 820}, service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": cookie, "url": base}])
            pg = ctx.new_page()
            pg.goto(f"{base}/#settings", wait_until="domcontentloaded")
            pg.wait_for_selector(".node-card .node-status--online", timeout=20000)
            pg.locator(".settings-nodes").scroll_into_view_if_needed()
            pg.wait_for_timeout(200)
            pg.screenshot(path=str(SHOT_DIR / "settings-nodes-online.png"))
            mctx = br.new_context(viewport={"width": 375, "height": 812}, service_workers="block")
            mctx.add_cookies([{"name": "tb_session", "value": cookie, "url": base}])
            mpg = mctx.new_page()
            mpg.goto(f"{base}/#settings", wait_until="domcontentloaded")
            mpg.wait_for_selector(".node-card", timeout=20000)
            mpg.locator(".settings-nodes").scroll_into_view_if_needed()
            mpg.wait_for_timeout(200)
            print(f"\nSettings -> Nodes overflow-free at 375px: "
                  f"{mpg.evaluate('() => document.documentElement.scrollWidth <= window.innerWidth')}")
            mpg.screenshot(path=str(SHOT_DIR / "settings-nodes-mobile.png"))
            ctx.close()
            mctx.close()
            br.close()
        print(f"screenshots in {SHOT_DIR}")
    finally:
        daemon.stop()
        server.should_exit = True
    return 0


if __name__ == "__main__":
    sys.exit(main())
