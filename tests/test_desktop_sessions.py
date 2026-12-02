"""Milestone 3 tests: isolated project desktop sessions & priority lease broker (#79)."""
import base64
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agentcore import desktop  # noqa: E402
from sandboxctl.desktop_sessions import (  # noqa: E402
    DesktopSessionBroker,
    DesktopSessionError,
    PRIMARY_SESSION_ID,
)

fails = []

# Minimal valid 1x1 PNG bytes for screenshot capture mocks
_PNG_B64 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
).decode()


def check(name, cond, detail=""):
    if cond:
        print(f"PASS {name}")
    else:
        print(f"FAIL {name}: {detail}")
        fails.append(f"{name}: {detail}")


class _MockSandbox:
    def __init__(self):
        self.commands = []
        self.detached = []
        self.lock = threading.Lock()

    def vnc_password(self, user_id):
        return f"pass-{user_id}"

    def run(self, user_id, cmd, stdin=None, timeout=30):
        with self.lock:
            self.commands.append((user_id, cmd))
        if "dbus.addr" in cmd:
            return {"rc": 0, "out": f"unix:path=/tmp/dbus-{len(self.commands)}\n", "err": ""}
        if "scrot" in cmd and "base64" in cmd:
            return {"rc": 0, "out": _PNG_B64, "err": ""}
        return {"rc": 0, "out": "ok\n", "err": ""}

    def exec_detached(self, user_id, cmd):
        with self.lock:
            self.detached.append((user_id, cmd))
        return {"rc": 0, "out": "", "err": ""}


def main():
    # Speed up settle sleeps in test only
    desktop._SETTLE_S = 0.0
    desktop._OPEN_SETTLE_S = 0.0

    sb = _MockSandbox()
    broker = DesktopSessionBroker(max_project_desktops=2, idle_s=60.0, lease_s=30.0)
    uid = 101

    # 1. Lazy provisioning: snapshot starts with primary :1 only (zero project sessions)
    snap0 = broker.snapshot(uid)
    check("starts with primary :1 only and 0 active project desktops",
          len(snap0["sessions"]) == 1 and snap0["sessions"][0]["session_id"] == PRIMARY_SESSION_ID
          and snap0["sessions"][0]["display"] == ":1" and snap0["active_project_desktops"] == 0,
          str(snap0))

    # 2. Simultaneous multi-project GUI sessions inside the SAME container
    cfg_p1 = {
        "_desktop_broker": broker, "_project": 11, "_desktop_role": "worker",
        "_desktop_holder": "project:11:worker", "_desktop_wait_s": 0.1,
    }
    cfg_p2 = {
        "_desktop_broker": broker, "_project": 22, "_desktop_role": "worker",
        "_desktop_holder": "project:22:worker", "_desktop_wait_s": 0.1,
    }
    ok1, out1 = desktop.execute("desktop.screenshot", {}, sb, uid, cfg=cfg_p1)
    ok2, out2 = desktop.execute("desktop.screenshot", {}, sb, uid, cfg=cfg_p2)
    check("both project 11 and project 22 take isolated screenshots",
          ok1 and ok2 and "desktop-project-11" in out1 and "desktop-project-22" in out2,
          f"{ok1}:{out1} / {ok2}:{out2}")

    s1 = broker.get_session(uid, "project-11")
    s2 = broker.get_session(uid, "project-22")
    check("concurrent projects get distinct displays, xauth, runtime, home, chrome profiles",
          s1.display != s2.display and s1.display != ":1" and s2.display != ":1"
          and s1.xauth != s2.xauth and s1.runtime_dir != s2.runtime_dir
          and s1.home_dir != s2.home_dir and s1.chrome_dir != s2.chrome_dir
          and s1.novnc_port != s2.novnc_port and s1.novnc_port != 6080,
          f"s1={s1.display}/{s1.xauth}/{s1.novnc_port} s2={s2.display}/{s2.xauth}/{s2.novnc_port}")

    # Verify ZERO fixed /tmp/d.png usage anywhere
    scrot_cmds = [c for _, c in sb.commands if "scrot" in c]
    check("never uses fixed /tmp/d.png; every scrot uses unique /tmp/tb-shot-* path",
          len(scrot_cmds) >= 2 and all("/tmp/d.png" not in c and "/tmp/tb-shot-" in c for c in scrot_cmds),
          str(scrot_cmds))

    # 3. Browser isolation: desktop.open chromium injects isolated --user-data-dir per project
    desktop.execute("desktop.open", {"app": "chromium https://example.com"}, sb, uid, cfg=cfg_p1)
    desktop.execute("desktop.open", {"app": "chromium https://example.org"}, sb, uid, cfg=cfg_p2)
    check("chromium launches with isolated --user-data-dir and DISPLAY per project",
          len(sb.detached) == 2
          and f"DISPLAY={s1.display}" in sb.detached[0][1]
          and f"--user-data-dir={s1.chrome_dir}" in sb.detached[0][1]
          and f"DISPLAY={s2.display}" in sb.detached[1][1]
          and f"--user-data-dir={s2.chrome_dir}" in sb.detached[1][1],
          str(sb.detached))

    # 4. Slot cap queuing: 3rd project cannot exceed max_project_desktops=2
    cfg_p3 = {
        "_desktop_broker": broker, "_project": 33, "_desktop_role": "worker",
        "_desktop_holder": "project:33:worker", "_desktop_wait_s": 0.05,
    }
    ok3, out3 = desktop.execute("desktop.screenshot", {}, sb, uid, cfg=cfg_p3)
    check("3rd project respects slot cap and reports waiting for desktop slot",
          not ok3 and "waiting for desktop slot" in out3.lower(), out3)

    # Non-GUI work does not touch broker or consume slots (broker state untouched)
    check("active project desktops remains capped at 2",
          broker.snapshot(uid)["active_project_desktops"] == 2)

    # 5. Within-project mutual exclusion & priority preemption (manager > worker)
    # Another worker of same priority cannot steal project-11's lease
    cfg_p1_other = {
        "_desktop_broker": broker, "_project": 11, "_desktop_role": "worker",
        "_desktop_holder": "project:11:worker-b", "_desktop_wait_s": 0.05,
    }
    ok_b, out_b = desktop.execute("desktop.click", {"x": 10, "y": 10}, sb, uid, cfg=cfg_p1_other)
    check("same-priority worker blocked while session is leased",
          not ok_b and "currently controlled" in out_b.lower(), out_b)

    # Manager (higher priority) preempts worker cleanly
    cfg_p1_mgr = {
        "_desktop_broker": broker, "_project": 11, "_desktop_role": "manager",
        "_desktop_holder": "project:11:manager", "_desktop_wait_s": 0.05,
    }
    # Mutating action by manager right after taking over MUST fail with stale_frame until screenshot!
    ok_stale_mgr, out_stale_mgr = desktop.execute("desktop.click", {"x": 20, "y": 20}, sb, uid, cfg=cfg_p1_mgr)
    check("mutating action after ownership handoff refused until fresh screenshot",
          not ok_stale_mgr and "stale desktop view" in out_stale_mgr.lower(), out_stale_mgr)

    # After manager takes a fresh screenshot, click succeeds!
    ok_obs, _ = desktop.execute("desktop.screenshot", {}, sb, uid, cfg=cfg_p1_mgr)
    ok_clk, _ = desktop.execute("desktop.click", {"x": 20, "y": 20}, sb, uid, cfg=cfg_p1_mgr)
    check("fresh screenshot clears stale-frame guard and allows coherent multi-action clicks",
          ok_obs and ok_clk, f"obs={ok_obs} clk={ok_clk}")

    # 6. User takeover preempts manager & blocks agents until released, then forces stale-frame refresh
    broker.user_takeover(uid, "project-11", sandbox=sb)
    snap_tk = broker.snapshot(uid)
    p11_pub = next(s for s in snap_tk["sessions"] if s["session_id"] == "project-11")
    check("user takeover immediately claims highest priority",
          p11_pub["user_takeover"] is True and p11_pub["holder_role"] == "user_takeover",
          str(p11_pub))
    ok_during_tk, out_during_tk = desktop.execute("desktop.click", {"x": 5, "y": 5}, sb, uid, cfg=cfg_p1_mgr)
    check("manager blocked while user holds takeover",
          not ok_during_tk and "user_takeover" in out_during_tk, out_during_tk)
    broker.user_release(uid, "project-11")
    ok_post_tk, out_post_tk = desktop.execute("desktop.click", {"x": 5, "y": 5}, sb, uid, cfg=cfg_p1_mgr)
    check("after user releases takeover, agent must take fresh screenshot before clicking",
          not ok_post_tk and "stale desktop view" in out_post_tk.lower(), out_post_tk)

    # 7. Deadlock avoidance: parent holding scarce slot spawns child needing another slot
    # Currently 2/2 slots used (project-11 held by project:11:manager, project-22 held by project:22:worker)
    cfg_child = {
        "_desktop_broker": broker, "_project": 44, "_desktop_role": "subagent",
        "_desktop_holder": "subagent:900", "_desktop_parent_holder": "project:22:worker",
        "_desktop_wait_s": 0.05,
    }
    ok_child, out_child = desktop.execute("desktop.screenshot", {}, sb, uid, cfg=cfg_child)
    check("deadlock avoidance yields parent scarce slot so child proceeds",
          ok_child and broker.get_session(uid, "project-44") is not None,
          f"{ok_child}:{out_child}")

    # 8. Clean teardown preserves /config/workspace and frees slot for waiting project 33
    n_cmds_before = len(sb.commands)
    released = broker.release_project(uid, 44, sandbox=sb)
    teardown_cmds = [c for _, c in sb.commands[n_cmds_before:]]
    check("release_project kills session pids and removes temp dirs without touching /config/workspace",
          released and any("xvfb.pid" in c and "/config/workspace" not in c for c in teardown_cmds),
          str(teardown_cmds))

    # Now project 33 acquires the freed slot immediately!
    ok3_now, out3_now = desktop.execute("desktop.screenshot", {}, sb, uid, cfg=cfg_p3)
    check("waiting project 33 acquires slot after project 44 teardown",
          ok3_now and broker.get_session(uid, "project-33") is not None,
          f"{ok3_now}:{out3_now}")

    # 9. Idle reclamation reaps unheld idle project sessions
    broker.release_holder(uid, "project:33:worker")
    broker.release_holder(uid, "project:11:manager")
    reaped = broker.reclaim_idle(sandbox=sb, now=time.time() + 120.0)
    check("reclaim_idle reaps idle project sessions and preserves primary :1",
          set(reaped) == {"project-11", "project-33"}
          and broker.snapshot(uid)["active_project_desktops"] == 0
          and broker.get_session(uid, PRIMARY_SESSION_ID) is not None,
          f"reaped={reaped}")

    # 10. Cross-account isolation: user 202 cannot see user 101's project sessions
    broker.acquire(uid, sb, session_id="project-77", project_id=77, holder_id="project:77:worker")
    check("owner scoping isolates sessions per account",
          broker.get_session(202, "project-77") is None
          and broker.snapshot(202)["active_project_desktops"] == 0)

    print(f"\nSUMMARY: {len(fails)} failures")
    if fails:
        sys.exit(1)


if __name__ == "__main__":
    main()
