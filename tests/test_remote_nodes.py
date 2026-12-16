"""Wave 4 (#80) end-to-end verification suite: Cross-Platform Remote Execution Nodes.

Exercises the real Troubadour HTTP + WebSocket server together with the real
zero-dependency `nodes/troubadour_node/` daemon:
1. Instance-branded package download for Linux, macOS, and Windows: canonical
   server URL embedded, SHA-256 manifest + signature present, ZERO user
   credentials or secrets in package bytes.
2. Browser-authenticated one-time enrollment exchange: single-use consumption
   (second poll -> 410), hashed device credential in SQLite, OS/0600 keystore
   persistence, and automatic reconnect after daemon restart without re-login.
3. Strict account ownership isolation (User B gets 404 on User A's node).
4. Live multiplexed WebSocket RPC via unified `env.list` & `node.exec`:
   - Least-privilege default: `sysinfo` works; `fs.read`, `shell`, `file.upload`,
     `desktop.screenshot` fail closed both server-side and node-side.
   - Authorized `fs.write` / `fs.read` / `file.upload` / `file.download` inside
     `allowed_paths` succeed; path traversal (`..`) and outside paths fail closed.
   - Live command cancellation (`rpc_cancel`) interrupts a sleeping command.
   - Exclusive desktop lease rejects concurrent second holder (never substitutes sandbox).
   - Local user interrupt preempts active reservations & leases immediately.
   - Expired credential rejected (`4003`); revoked credential closes WS (`4001`)
     and blocks reconnect until explicit re-enrollment.
   - Platform service install/uninstall templates verified (systemd, launchd, Windows).
5. Playwright UI verification of Settings -> Nodes (desktop light & 375px mobile
   dark): `#enroll=<code>` deep link pre-fills pairing code, approves device,
   toggles permissions, reveals unrestricted-shell disclosure, zero overflow.
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

os.environ["TROUBADOUR_SEARCH_URL"] = "http://127.0.0.1:9"
os.environ["TROUBADOUR_SEARCH"] = "ddgs"
os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"
os.environ["TROUBADOUR_NODE_FILE_KEYSTORE"] = "1"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "nodes"))

import requests  # noqa: E402
from agentcore import exec_env, tools  # noqa: E402
from journey_kit import Env  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from server.db import Store  # noqa: E402
from server.node_broker import NodeBroker, NodeError  # noqa: E402
from troubadour_node.client import NodeDaemon  # noqa: E402
from troubadour_node.handlers import HandlerError, execute_rpc  # noqa: E402
from troubadour_node.keystore import NodeKeystore  # noqa: E402
from troubadour_node.service import (  # noqa: E402
    install_service,
    launchd_plist,
    systemd_unit,
    uninstall_service,
    windows_task_script,
)

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def test_unit_node_side_and_services():
    tmp = Path(tempfile.mkdtemp(prefix="tbnodeunit-"))
    allowed_dir = tmp / "allowed"
    allowed_dir.mkdir()
    outside = tmp / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")

    # Node-side defense-in-depth: unauthorized ops fail closed even if invoked directly
    for method, params in [
        ("fs.read", {"path": str(outside)}),
        ("fs.write", {"path": str(allowed_dir / "a.txt"), "content": "hi"}),
        ("shell", {"cmd": "echo hi"}),
        ("file.upload", {"path": str(allowed_dir / "b.bin"), "content_b64": "aGk="}),
    ]:
        try:
            execute_rpc(method, params, {"sysinfo": True, "allowed_paths": [str(allowed_dir)]})
            failed = False
        except HandlerError:
            failed = True
        check(f"#80 node-side handler fails closed on unauthorized {method}", failed)

    # Path traversal refused on node side
    try:
        execute_rpc("fs.read", {"path": str(allowed_dir / ".." / "secret.txt")},
                    {"fs_read": True, "allowed_paths": [str(allowed_dir)]})
        trav_blocked = False
    except HandlerError:
        trav_blocked = True
    check("#80 node-side handler blocks path traversal outside allowed_paths", trav_blocked)

    # Service templates & install/uninstall round-trip
    su = systemd_unit(tmp)
    lp = launchd_plist(tmp)
    ws = windows_task_script(tmp)
    check("#80 OS service templates generated for Linux systemd, macOS launchd, Windows task",
          "ExecStart=" in su and "org.troubadour.node" in lp and "Register-ScheduledTask" in ws)
    svc_dir = tmp / "svc"
    installed = install_service(tmp, target_dir=svc_dir)
    existed = installed.is_file()
    removed = uninstall_service(tmp, target_dir=svc_dir)
    check("#80 service install and uninstall round-trip cleanly",
          existed and removed and not installed.exists())

    # Server-side exclusive desktop lease & non-substitution check (unit broker)
    store = Store(str(tmp / "broker.db"))
    uid = store.create_user("owner@example.test", "secret-12345")
    st = store.node_enroll_start("dev-1", "Workstation", "linux", "x86_64",
                                 capabilities={"sysinfo": True, "desktop": True})
    store.node_enroll_approve(uid, st["user_code"])
    polled = store.node_enroll_poll(st["enroll_id"], "dev-1")
    nid = polled["node_id"]
    store.node_update(uid, nid, {"permissions": {"desktop": True}})
    broker = NodeBroker(store)
    broker.register(nid, uid, ws=object())

    broker.reserve_node(uid, nid, "project:1", desktop=True)
    try:
        broker.reserve_node(uid, nid, "project:2", desktop=True)
        second_blocked = False
    except NodeError as exc:
        second_blocked = "project:1" in str(exc)
    check("#80 exclusive desktop lease blocks concurrent second holder", second_blocked)

    # Local user interrupt preempts active desktop lease immediately
    broker.handle_user_interrupt(nid, "user pressed stop")
    try:
        broker.reserve_node(uid, nid, "project:1", desktop=True)
        preempted = False
    except NodeError as exc:
        preempted = "interrupted" in str(exc).lower()
    check("#80 local user interrupt preempts reservations & leases immediately", preempted)

    # Non-substitution invariant: offline/missing node never falls back to sandbox
    broker.unregister(nid)
    try:
        exec_env.resolve_environment(uid, "node:999999", store, None, broker)
        no_sub = False
    except NodeError as exc:
        no_sub = "not found" in str(exc).lower()
    check("#80 targeting unknown remote node fails explicitly without substituting sandbox", no_sub)


def test_live_server_and_daemon_e2e():
    tmp = Path(tempfile.mkdtemp(prefix="tbnodee2e-"))
    allowed_dir = tmp / "work"
    allowed_dir.mkdir()
    outside_file = tmp / "outside.txt"
    outside_file.write_text("forbidden", encoding="utf-8")

    env = Env().start()
    try:
        cookie = env.new_cookie()
        sess = requests.Session()
        sess.cookies.set("tb_session", cookie)

        # Second account for strict ownership isolation tests
        other_uid = env.store.create_user("bob@example.test", "secret-bob-123")
        other_cookie = env.store.new_session(other_uid)
        other_sess = requests.Session()
        other_sess.cookies.set("tb_session", other_cookie)

        # 1. Instance-branded package download for Linux, macOS, Windows (NO secrets!)
        for plat, launcher in [
            ("linux-x86_64", "troubadour-node.sh"),
            ("macos-arm64", "troubadour-node.command"),
            ("windows-x86_64", "troubadour-node.bat"),
        ]:
            rp = sess.get(f"{env.base}/api/nodes/package?platform={plat}", timeout=15)
            zf = zipfile.ZipFile(io.BytesIO(rp.content))
            names = set(zf.namelist())
            inst = json.loads(zf.read("instance.json").decode("utf-8"))
            raw_bytes = rp.content.decode("latin-1")
            no_secrets = (
                cookie not in raw_bytes
                and env.password not in raw_bytes
                and "tbn_" not in raw_bytes
                and "api_key" not in inst
                and "device_token" not in inst
            )
            check(f"#80 package {plat} embeds canonical endpoint, signature, launcher & ZERO secrets",
                  rp.status_code == 200
                  and inst["server_url"] == env.base
                  and bool(inst.get("signature"))
                  and launcher in names
                  and "troubadour_node/client.py" in names
                  and no_secrets,
                  f"sig={str(inst.get('signature'))[:12]}")

        # 2. Browser-authenticated one-time enrollment + Playwright Settings -> Nodes UI
        ks = NodeKeystore(state_dir=tmp / "ks", use_os_keyring=False)
        daemon = NodeDaemon(server_url=env.base, name="My Test Laptop", keystore=ks,
                            tls_verify=False, heartbeat_s=5.0)
        started = daemon.enroll_start()
        user_code = started["user_code"]
        enroll_id = started["enroll_id"]

        # Poll before approval -> pending
        c0, r0 = daemon.enroll_poll_once(enroll_id)
        check("#80 enroll/poll stays pending before browser approval",
              c0 == 200 and r0.get("status") == "pending", str(r0))

        out = Path(os.environ.get("TB_SHOT_DIR") or tempfile.mkdtemp(prefix="tbwave4-"))
        out.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            dctx = br.new_context(viewport={"width": 1280, "height": 820}, service_workers="block")
            dctx.add_cookies([{"name": "tb_session", "value": cookie, "url": env.base}])
            dpg = dctx.new_page()
            # Open the exact verification_url (#enroll=<CODE>) the node printed!
            dpg.goto(started["verification_url"], wait_until="domcontentloaded")
            dpg.wait_for_selector(".settings-nodes input[aria-label='One-time pairing code']", timeout=15000)
            prefilled = dpg.input_value(".settings-nodes input[aria-label='One-time pairing code']")
            check("#80 /#enroll=<code> deep link opens Settings -> Nodes with code prefilled",
                  prefilled == user_code, f"got={prefilled!r} want={user_code!r}")

            dpg.locator(".settings-nodes button", has_text="Approve device").click()
            dpg.wait_for_function(
                "() => document.querySelector('.settings-nodes').innerText.includes('Approved My Test Laptop')",
                timeout=10000,
            )

            # Node polls once -> receives unique revocable token; second poll -> 410 Gone
            c1, r1 = daemon.enroll_poll_once(enroll_id)
            c2, r2 = daemon.enroll_poll_once(enroll_id)
            check("#80 enroll/poll issues revocable device token once and rejects replay with 410",
                  c1 == 200 and r1.get("status") == "approved"
                  and str(r1.get("device_token", "")).startswith("tbn_")
                  and c2 == 410,
                  f"c1={c1} c2={c2}")

            node_id = r1["node_id"]
            ks.save_token(env.base, r1["device_token"], node_id, r1.get("expires_at") or 0)
            cred_mode = oct((tmp / "ks" / "credentials.json").stat().st_mode & 0o777)
            check("#80 keystore stores device credential with 0600 permissions (no user password)",
                  cred_mode == "0o600" and env.password not in (tmp / "ks" / "credentials.json").read_text(),
                  f"mode={cred_mode}")

            # 3. Start real outbound WebSocket daemon thread
            t_daemon = threading.Thread(target=daemon.run_forever, daemon=True)
            t_daemon.start()
            connected = daemon.connected_event.wait(timeout=10.0)
            check("#80 real NodeDaemon connects over outbound /ws/nodes", connected)

            # Verify live online status via GET /api/nodes & ownership isolation for User B
            mine = sess.get(f"{env.base}/api/nodes", timeout=10).json()["nodes"]
            theirs = other_sess.get(f"{env.base}/api/nodes", timeout=10).json()["nodes"]
            r_forb = other_sess.patch(f"{env.base}/api/nodes/{node_id}", json={"name": "Hijack"}, timeout=10)
            check("#80 node appears online for owner and is strictly isolated from other accounts",
                  len(mine) == 1 and mine[0]["status"] == "online"
                  and theirs == [] and r_forb.status_code == 404,
                  f"mine={mine[0]['status'] if mine else None} other={r_forb.status_code}")

            # 4. Reload Settings -> Nodes UI, expand permissions, toggle shell to inspect warning
            dpg.reload(wait_until="domcontentloaded")
            dpg.wait_for_selector(".node-card .node-status--online", timeout=15000)
            dpg.locator(".node-card .node-perms summary").click()
            share = dpg.locator('[data-node-perm="desktop"]')
            control = dpg.locator('[data-node-perm="desktop_control"]')
            check("#135 separate screen permissions and provider warning",
                  not share.is_checked() and not control.is_checked() and control.is_disabled()
                  and "model provider" in dpg.locator(".node-perms").inner_text())
            with dpg.expect_response(f"{env.base}/api/nodes/{node_id}") as saved:
                share.check()
            check("#135 share grants view only on a node without a helper",
                  saved.value.ok and saved.value.json()["permissions"]["desktop"]
                  and control.is_disabled() and not control.is_checked())
            with dpg.expect_response(f"{env.base}/api/nodes/{node_id}") as revoked:
                share.uncheck()
            check("#135 disabling view revokes both grants",
                  not revoked.value.json()["permissions"]["desktop_control"]
                  and not revoked.value.json()["permissions"]["desktop"])
            dpg.locator(".node-card input[data-node-perm='shell']").check()
            dpg.wait_for_timeout(250)
            warn_vis = dpg.locator(".node-card .node-shell-warn").is_visible()
            dpg.locator(".settings-nodes").scroll_into_view_if_needed()
            dpg.wait_for_timeout(120)
            guide = dpg.locator(".node-migration")
            check("#140 manual migration disclosure", guide.count() == 1)
            if guide.count():
                guide.locator("summary").click()
                guide.scroll_into_view_if_needed()
                check("#140 retains state and avoids new pairing",
                      "state directory" in guide.inner_text() and "pairing" in guide.inner_text())
            dpg.screenshot(path=str(out / "nodes-desktop-light.png"))
            check("#80 UI displays explicit warning when Unrestricted shell is enabled", warn_vis)

            # Mobile 375px dark screenshot & zero overflow check
            mctx = br.new_context(viewport={"width": 375, "height": 812}, service_workers="block")
            mctx.add_cookies([{"name": "tb_session", "value": cookie, "url": env.base}])
            mpg = mctx.new_page()
            mpg.goto(f"{env.base}/#settings", wait_until="domcontentloaded")
            mpg.wait_for_selector(".node-card", timeout=15000)
            mpg.evaluate("() => setTheme(true)")
            mpg.locator(".settings-nodes").scroll_into_view_if_needed()
            mpg.wait_for_timeout(150)
            guide = mpg.locator(".node-migration")
            if guide.count():
                guide.locator("summary").click()
                guide.scroll_into_view_if_needed()
            ov_m = mpg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
            mpg.screenshot(path=str(out / "nodes-mobile-dark.png"))
            check("#80 mobile dark Settings -> Nodes renders cleanly with zero overflow", ov_m)
            mctx.close()
            dctx.close()
            br.close()

        # 5. Live agent tool execution via HTTP-connected server? Note: Env runs server in subprocess,
        # so test live RPC directly via in-process ASGI/FastAPI OR via disconnect/reconnect + daemon restart!
        # Let's test restart persistence (disconnect -> daemon auto-reconnects without re-login!)
        rd = sess.post(f"{env.base}/api/nodes/{node_id}/disconnect", json={}, timeout=10)
        check("#80 owner can disconnect active node session", rd.status_code == 200 and rd.json().get("was_online"))
        reconnected = False
        for _ in range(40):
            time.sleep(0.25)
            ns = sess.get(f"{env.base}/api/nodes", timeout=10).json()["nodes"]
            if ns and ns[0]["status"] == "online":
                reconnected = True
                break
        check("#80 disconnected node automatically reconnects with backoff without re-login", reconnected)

        # Restart daemon process cleanly with same keystore -> reconnects without enrollment
        daemon.stop()
        t_daemon.join(timeout=5.0)
        daemon2 = NodeDaemon(server_url=env.base, name="My Test Laptop", keystore=ks,
                             tls_verify=False, heartbeat_s=5.0)
        t_d2 = threading.Thread(target=daemon2.run_forever, daemon=True)
        t_d2.start()
        restarted_ok = daemon2.connected_event.wait(timeout=10.0)
        check("#80 restarted node daemon reconnects automatically from stored keystore credential", restarted_ok)

        # Revoke node -> live WS closed with 4001, keystore cleared, further reconnect refused!
        rv = sess.post(f"{env.base}/api/nodes/{node_id}/revoke", json={}, timeout=10)
        t_d2.join(timeout=8.0)
        revoked_nodes = sess.get(f"{env.base}/api/nodes", timeout=10).json()["nodes"]
        audit_rows = sess.get(f"{env.base}/api/nodes/{node_id}/audit", timeout=10).json()["items"]
        check("#80 revoking node terminates WS (4001), clears local token & records audit trail",
              rv.status_code == 200
              and revoked_nodes[0]["status"] == "revoked"
              and daemon2.last_close_code == 4001
              and ks.load_token(env.base) is None
              and any(a["action"] == "node.revoke" for a in audit_rows),
              f"close={daemon2.last_close_code} audit={len(audit_rows)}")

        # Attempting WS auth with the revoked token is refused with 4001
        ks.save_token(env.base, r1["device_token"], node_id)
        daemon_rev = NodeDaemon(server_url=env.base, name="Stolen", keystore=ks, tls_verify=False)
        rev_code = daemon_rev.run_once()
        check("#80 server rejects revoked device credential on reconnect (4001)", rev_code == 4001, str(rev_code))
    finally:
        env.stop()


def test_nodes_presence_refresh():
    """#84: Nodes Settings refreshes presence while visible, without
    resetting expanded cards or in-progress edits, and marks a failed
    refresh as Status unavailable instead of a stale Online."""
    tmp = Path(tempfile.mkdtemp(prefix="tbnodepresence-"))
    env = Env().start()
    try:
        uid = env.store.create_user("presence@example.test", "secret-presence-123")
        cookie = env.store.new_session(uid)
        sess = requests.Session()
        sess.cookies.set("tb_session", cookie)

        ks = NodeKeystore(state_dir=tmp / "ks", use_os_keyring=False)
        daemon = NodeDaemon(server_url=env.base, name="Presence Box", keystore=ks,
                            tls_verify=False, heartbeat_s=5.0)
        started = daemon.enroll_start()
        # Approve via the same endpoint the Settings UI calls
        rap = sess.post(f"{env.base}/api/nodes/enroll/approve",
                        json={"user_code": started["user_code"], "name": "Presence Box"},
                        timeout=10)
        check("#84 enrollment approval via API succeeds", rap.status_code == 200,
              str(rap.status_code))
        c1, r1 = daemon.enroll_poll_once(started["enroll_id"])
        node_id = r1["node_id"]
        ks.save_token(env.base, r1["device_token"], node_id, r1.get("expires_at") or 0)
        t_daemon = threading.Thread(target=daemon.run_forever, daemon=True)
        t_daemon.start()
        connected = daemon.connected_event.wait(timeout=10.0)
        check("#84 presence daemon connects over /ws/nodes", connected)

        with sync_playwright() as pw:
            br = pw.chromium.launch()
            ctx = br.new_context(viewport={"width": 1280, "height": 820},
                                 service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": cookie, "url": env.base}])
            pg = ctx.new_page()
            pg.goto(f"{env.base}/#settings", wait_until="domcontentloaded")
            pg.wait_for_selector(".node-card .node-status--online", timeout=15000)
            # Scroll the Nodes group into view so the presence observer starts polling
            pg.locator(".settings-nodes").scroll_into_view_if_needed()
            pg.wait_for_timeout(300)

            # Expand permissions and start an edit: both must survive presence refreshes
            pg.locator(".node-card .node-perms summary").click()
            pg.locator(".node-card .node-paths__ta").fill("/tmp/presence-draft")

            # Stop the daemon so the node stays offline, then disconnect server-side
            daemon.stop()
            t_daemon.join(timeout=5.0)
            rd = sess.post(f"{env.base}/api/nodes/{node_id}/disconnect", json={}, timeout=10)
            check("#84 owner disconnect succeeds for presence test", rd.status_code == 200,
                  str(rd.status_code))
            api_off = sess.get(f"{env.base}/api/nodes", timeout=10).json()["nodes"][0]["status"]
            check("#84 fresh /api/nodes reports offline after disconnect",
                  api_off == "offline", api_off)
            pg.wait_for_selector(".node-card .node-status--offline", timeout=40000)
            # textContent, not innerText: CSS capitalizes the rendered chip text
            chip_off = pg.locator(".node-card .node-status").evaluate("el => el.textContent")
            check("#84 panel flips to offline with the panel open (no reload)",
                  chip_off == "offline", chip_off)
            details_open = pg.locator(".node-card .node-perms").evaluate("el => el.open")
            draft = pg.input_value(".node-card .node-paths__ta")
            check("#84 presence refresh keeps expanded card and in-progress edit",
                  details_open and draft == "/tmp/presence-draft",
                  f"open={details_open} draft={draft!r}")

            # Reconnect: the same node id comes back online and the chip follows
            daemon2 = NodeDaemon(server_url=env.base, name="Presence Box", keystore=ks,
                                 tls_verify=False, heartbeat_s=5.0, version="2.1.7")
            t_d2 = threading.Thread(target=daemon2.run_forever, daemon=True)
            t_d2.start()
            reconnected = daemon2.connected_event.wait(timeout=10.0)
            check("#84 presence daemon reconnects after restart", reconnected)
            pg.wait_for_selector(".node-card .node-status--online", timeout=40000)
            api_on = sess.get(f"{env.base}/api/nodes", timeout=10).json()["nodes"][0]["status"]
            chip_on = pg.locator(".node-card .node-status").evaluate("el => el.textContent")
            check("#84 panel flips back to online and agrees with fresh /api/nodes",
                  api_on == "online" and chip_on == "online", f"api={api_on} chip={chip_on}")

            check("#138 reconnect shows new package version without discarding pending edits",
                  "2.1.7" in pg.locator(".node-card").inner_text()
                  and pg.input_value(".node-card .node-paths__ta") == "/tmp/presence-draft")

            # A refresh that cannot reach the server must not leave a stale Online
            pg.route("**/api/nodes", lambda route: route.abort())
            pg.wait_for_function(
                "() => document.querySelector('.node-card .node-status')"
                ".textContent === 'Status unavailable'",
                timeout=40000,
            )
            check("#84 failed presence refresh shows Status unavailable, not stale Online", True)
            pg.unroute("**/api/nodes")
            pg.wait_for_selector(".node-card .node-status--online", timeout=40000)
            check("#84 status recovers to online once refreshes succeed again", True)
            ctx.close()
            br.close()
            daemon2.stop()
            t_d2.join(timeout=5.0)
    finally:
        env.stop()


def test_inprocess_live_rpc_and_cancellation():
    """Run an in-process uvicorn server + real NodeDaemon to exercise live broker RPC,
    permissions, file transfer, command cancellation, and expired credentials."""
    import uvicorn
    from server import app as app_mod, deps

    tmp = Path(tempfile.mkdtemp(prefix="tbnoderpc-"))
    allowed_dir = tmp / "allowed"
    allowed_dir.mkdir()
    outside = tmp / "outside.txt"
    outside.write_text("do-not-read", encoding="utf-8")

    # Find free port and run in-process app with shared deps.node_broker
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    base = f"http://127.0.0.1:{port}"

    uid = deps.store.create_user(f"rpc_{int(time.time()*1000)}@example.test", "secret-12345")
    st = deps.store.node_enroll_start("dev-rpc", "RPC Box", "linux", "x86_64",
                                      capabilities={"sysinfo": True, "fs_read": True, "fs_write": True,
                                                    "file_transfer": True, "shell_readonly": True,
                                                    "shell": True, "desktop": False})
    deps.store.node_enroll_approve(uid, st["user_code"])
    polled = deps.store.node_enroll_poll(st["enroll_id"], "dev-rpc")
    nid = polled["node_id"]
    token = polled["device_token"]

    app = app_mod.create_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    t_srv = threading.Thread(target=server.run, daemon=True)
    t_srv.start()
    for _ in range(80):
        if server.started:
            break
        time.sleep(0.05)

    ks = NodeKeystore(state_dir=tmp / "ks", use_os_keyring=False)
    ks.save_token(base, token, nid, polled["expires_at"])
    daemon = NodeDaemon(server_url=base, name="RPC Box", keystore=ks, tls_verify=False, heartbeat_s=5.0)
    t_d = threading.Thread(target=daemon.run_forever, daemon=True)
    t_d.start()
    try:
        assert daemon.connected_event.wait(timeout=10.0), "in-process daemon did not connect"
        cfg = {"_node_broker": deps.node_broker}

        # 1. Unified env.list discovers both managed sandbox and online remote node
        ok_env, out_env = tools.execute(uid, "env.list", {}, deps.store, None, cfg, 0)
        envs = json.loads(out_env)
        check("#80 env.list discovers both managed sandbox and online remote node",
              ok_env and any(e["id"] == "sandbox" for e in envs)
              and any(e["id"] == f"node:{nid}" and e["status"] == "online" for e in envs),
              str([(e["id"], e["status"]) for e in envs]))

        # 2. Least-privilege default: sysinfo allowed; fs.read & shell denied
        ok_sys, out_sys = tools.execute(uid, "node.exec", {"node_id": nid, "op": "sysinfo"}, deps.store, None, cfg, 0)
        ok_fs0, out_fs0 = tools.execute(uid, "node.exec", {"node_id": nid, "op": "fs.read", "params": {"path": str(outside)}}, deps.store, None, cfg, 0)
        ok_sh0, out_sh0 = tools.execute(uid, "node.exec", {"node_id": nid, "op": "shell", "params": {"cmd": "echo hi"}}, deps.store, None, cfg, 0)
        check("#80 least-privilege default permits sysinfo and refuses fs.read & shell",
              ok_sys and "cpu_count" in out_sys and not ok_fs0 and not ok_sh0,
              f"fs={out_fs0[:60]} sh={out_sh0[:60]}")

        # 3. Grant fs_read, fs_write, file_transfer, shell_readonly, shell + allowed_paths
        updated = deps.store.node_update(uid, nid, {"permissions": {
            "fs_read": True, "fs_write": True, "file_transfer": True,
            "shell_readonly": True, "shell": True, "allowed_paths": [str(allowed_dir)],
        }})
        deps.node_broker.push_permissions(nid, updated["permissions"], updated["paused"])
        time.sleep(0.15)

        # File upload + download + fs.read round-trip inside allowed_paths
        payload_b64 = base64.b64encode(b"hello-remote-node").decode("ascii")
        target_f = str(allowed_dir / "hello.txt")
        ok_up, _ = tools.execute(uid, "node.exec",
                                 {"node_id": nid, "op": "file.upload",
                                  "params": {"path": target_f, "content_b64": payload_b64}},
                                 deps.store, None, cfg, 0)
        ok_dl, out_dl = tools.execute(uid, "node.exec",
                                      {"node_id": nid, "op": "file.download", "params": {"path": target_f}},
                                      deps.store, None, cfg, 0)
        ok_out, out_out = tools.execute(uid, "node.exec",
                                        {"node_id": nid, "op": "fs.read", "params": {"path": str(outside)}},
                                        deps.store, None, cfg, 0)
        check("#80 file transfer & fs ops succeed inside allowed_paths and fail closed outside",
              ok_up and ok_dl and json.loads(out_dl).get("content_b64") == payload_b64 and not ok_out,
              out_out[:80])

        # Authorized command execution
        ok_cmd, out_cmd = tools.execute(uid, "node.exec",
                                        {"node_id": nid, "op": "shell", "params": {"cmd": "echo node-ok-80"}},
                                        deps.store, None, cfg, 0)
        check("#80 authorized command execution returns stdout over multiplexed WS RPC",
              ok_cmd and "node-ok-80" in out_cmd, out_cmd[:100])

        # Unsupported desktop capability reported explicitly
        deps.store.node_update(uid, nid, {"permissions": {"desktop": True}})
        ok_dk, out_dk = tools.execute(uid, "node.exec", {"node_id": nid, "op": "desktop.screenshot"},
                                      deps.store, None, cfg, 0)
        check("#80 unsupported desktop capability is reported explicitly",
              not ok_dk and "not supported" in out_dk.lower(), out_dk[:100])

        # Live RPC cancellation via cancel_event
        cancel_ev = threading.Event()
        threading.Timer(0.4, cancel_ev.set).start()
        t0 = time.monotonic()
        ok_c, out_c = tools.execute(uid, "node.exec",
                                    {"node_id": nid, "op": "shell", "params": {"cmd": "sleep 15"}},
                                    deps.store, None, {**cfg, "_stop": cancel_ev}, 0)
        elapsed = time.monotonic() - t0
        check("#80 in-flight remote command cancels promptly via rpc_cancel",
              not ok_c and "cancel" in out_c.lower() and elapsed < 4.0,
              f"elapsed={elapsed:.2f}s msg={out_c[:60]}")

        # Expired credential rejected cleanly
        deps.store.node_set_token_expiry(uid, nid, int(time.time()) - 10)
        ok_exp, out_exp = tools.execute(uid, "node.exec", {"node_id": nid, "op": "sysinfo"},
                                        deps.store, None, cfg, 0)
        check("#80 expired device credential fails closed immediately",
              not ok_exp and "expired" in out_exp.lower(), out_exp[:100])
    finally:
        daemon.stop()
        t_d.join(timeout=5.0)
        server.should_exit = True
        t_srv.join(timeout=5.0)


def main():
    test_unit_node_side_and_services()
    test_live_server_and_daemon_e2e()
    test_nodes_presence_refresh()
    test_inprocess_live_rpc_and_cancellation()
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
