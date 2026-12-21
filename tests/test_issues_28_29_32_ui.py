"""Regression & 4-viewport visual QA for issues #28, #29, and #32.

- #28: Agent changes name & avatar via identity.set -> live header repaint
  without reload, circular image clipped cleanly at desktop & narrow mobile
  breakpoints, next system prompt uses new name, owner resets avatar in Settings.
- #29: Configurable sandbox RAM/CPU/PIDs/SHM/shares ceilings, live docker update
  reconciliation when HostConfig differs, RAM admission control refusal, and
  explicit OOM-kill surfacing on exit 137.
- #32: Declarative document/code/checklist/timeline/link card components,
  sandboxed HTML document iframe carrying RAW_CSP with scripts inert,
  saved reusable card templates (card.save / card.list_saved / card.emit
  {template, values}), template schema-bypass rejection, Settings owner control,
  and APP_CSP unchanged.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.journey_kit import Env  # noqa: E402
from tests._png import PNG_1X1  # noqa: E402
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), str(detail)[:160]))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def test_unit_sandbox_limits_29() -> None:
    from sandboxctl.manager import SandboxError, SandboxManager

    # 1. Configurable create argv
    cmds: list[list[str]] = []

    def _fake_run(cmd, **_kw):
        cmds.append(list(cmd))
        rc, out = 0, ""
        if len(cmd) >= 3 and cmd[1] == "network" and cmd[2] == "inspect":
            rc = 1
        elif len(cmd) >= 2 and cmd[1] == "inspect":
            rc = 1
        elif len(cmd) >= 2 and cmd[1] == "port":
            out = "127.0.0.1:41234\n"

        class _R:
            returncode = rc
            stdout = out
            stderr = ""

        return _R()

    tmp_sb = tempfile.mkdtemp(prefix="tb29-")
    mgr = SandboxManager(
        root=tmp_sb, disk_floor_gb=1,
        memory="2g", cpus="2", pids_limit=512, shm_size="512m", cpu_shares=256,
        ram_reserve_gb=2.0,
    )
    with patch("sandboxctl.manager.subprocess.run", side_effect=_fake_run), \
         patch("sandboxctl.manager.host_mem_available_bytes", return_value=16 * 1024 ** 3), \
         patch.object(mgr, "_wait_ports", return_value={"novnc": 41234}):
        mgr.ensure(42)
    # 0. Defaults are unlimited: no ceiling flag is passed unless configured
    cmds0: list[list[str]] = []
    cmds_save = cmds
    cmds = cmds0
    mgr0 = SandboxManager(root=tempfile.mkdtemp(prefix="tb29u-"))
    with patch("sandboxctl.manager.subprocess.run", side_effect=_fake_run), \
         patch.object(mgr0, "_wait_ports", return_value={"novnc": 41234}):
        mgr0.ensure(43)
    cmds = cmds_save
    run0 = next((c for c in cmds0 if c[:2] == ["docker", "run"]), [])
    check("#29 default create passes no memory/cpus/pids/cpu-shares ceiling",
          run0 and not any(f in run0 for f in
                           ("--memory", "--memory-swap", "--cpus", "--pids-limit", "--cpu-shares"))
          and "--shm-size" in run0, str(run0))
    run_cmd = next((c for c in cmds if c[:2] == ["docker", "run"]), [])
    check("#29 create argv carries configurable memory/cpus/pids/shm/cpu-shares",
          "--memory" in run_cmd and "2g" in run_cmd
          and "--memory-swap" in run_cmd
          and "--cpus" in run_cmd and "2" in run_cmd
          and "--pids-limit" in run_cmd and "512" in run_cmd
          and "--shm-size" in run_cmd and "512m" in run_cmd
          and "--cpu-shares" in run_cmd and "256" in run_cmd,
          str(run_cmd))

    # 2. Live reconciliation via docker update when HostConfig differs
    upd_cmds: list[list[str]] = []

    def _fake_reconcile(cmd, **_kw):
        upd_cmds.append(list(cmd))
        out = ""
        if len(cmd) >= 4 and cmd[1] == "inspect" and "HostConfig" in cmd[3]:
            out = json.dumps({"Memory": 4 * 1024 ** 3, "NanoCpus": 4_000_000_000,
                              "PidsLimit": 1024, "CpuShares": 1024})

        class _R:
            returncode = 0
            stdout = out
            stderr = ""

        return _R()

    with patch("sandboxctl.manager.subprocess.run", side_effect=_fake_reconcile):
        changed = mgr.reconcile_limits(42)
    upd = next((c for c in upd_cmds if c[:2] == ["docker", "update"]), [])
    check("#29 reconcile_limits runs docker update when HostConfig differs",
          changed is True and "--memory" in upd and "2g" in upd
          and "--cpus" in upd and "2" in upd and "--pids-limit" in upd and "512" in upd,
          str(upd))

    # 3. Host RAM admission control refusal
    refused = ""
    with patch("sandboxctl.manager.host_mem_available_bytes", return_value=1 * 1024 ** 3):
        try:
            mgr._check_memory()
        except SandboxError as exc:
            refused = str(exc)
    check("#29 RAM admission control refuses overcommit with clear capacity error",
          "insufficient host memory" in refused and "2g" in refused, refused)

    # 4. OOM-kill surfacing on exit 137
    def _fake_oom(cmd, **_kw):
        if len(cmd) >= 2 and cmd[1] == "exec" and "bash" in cmd and "alloc" in cmd[-1]:
            class _R1:
                returncode = 137
                stdout = ""
                stderr = "Killed"
            return _R1()
        if len(cmd) >= 4 and cmd[1] == "inspect" and "OOMKilled" in cmd[3]:
            class _R2:
                returncode = 0
                stdout = "true\n"
                stderr = ""
            return _R2()
        class _R3:
            returncode = 0
            stdout = ""
            stderr = ""
        return _R3()

    with patch("sandboxctl.manager.subprocess.run", side_effect=_fake_oom):
        res = mgr.run(42, "python3 -c 'alloc'")
    check("#29 exit 137 + OOMKilled surfaces 'sandbox ran out of memory (limit 2g)'",
          res.get("oom") is True and "sandbox ran out of memory (limit 2g)" in res.get("err", ""),
          str(res))


def test_unit_cards_templates_32() -> None:
    from agentcore import cards
    from server.db import Store

    tmp = Path(tempfile.mkdtemp(prefix="tb32-unit-"))
    store = Store(str(tmp / "d.db"))
    uid = store.create_user("tpl@e.dev", "password-123")
    emitted: list[tuple[str, dict]] = []

    # Save valid template with placeholders
    ok, msg = cards.save_template(uid, {
        "name": "daily-kpi",
        "description": "KPI summary card",
        "spec": {
            "version": 1,
            "title": "{{heading}}",
            "components": [
                {"type": "stat", "label": "Active", "value": "{{count}}"},
                {"type": "checklist", "items": [{"text": "{{item}}", "done": True}]},
            ],
        },
    }, store)
    check("#32 card.save stores valid reusable template", ok, msg)

    # Emit from saved template with values
    ok2, msg2 = cards.emit_card(uid, {
        "template": "daily-kpi",
        "values": {"heading": "Morning KPIs", "count": 42, "item": "Backups verified"},
    }, store, lambda t, p: emitted.append((t, p)))
    check("#32 card.emit renders saved template and validates declaratively",
          ok2 and len(emitted) == 1 and emitted[0][1]["spec"]["title"] == "Morning KPIs"
          and emitted[0][1]["spec"]["components"][0]["value"] == "42",
          f"{ok2} {msg2}")

    # Security invariant: template trying to smuggle a non-catalog component MUST fail after substitution!
    store.card_template_save(uid, "smuggle", {
        "version": 1,
        "components": [{"type": "{{kind}}", "html": "<script>alert(1)</script>"}],
    })
    ok_bad, msg_bad = cards.emit_card(uid, {
        "template": "smuggle",
        "values": {"kind": "raw_html"},
    }, store, lambda t, p: emitted.append((t, p)))
    check("#32 template cannot bypass catalog validation with non-catalog component",
          not ok_bad and "unsupported component" in msg_bad, msg_bad)

    # Link component rejects javascript: URL
    ok_js, msg_js = cards.emit_card(uid, {
        "spec": {"version": 1, "components": [{"type": "link", "label": "bad", "url": "javascript:alert(1)"}]},
    }, store, lambda t, p: emitted.append((t, p)))
    check("#32 link component rejects javascript: URLs", not ok_js, msg_js)


def seed(store, uid, main_chat):
    store.claim_greeting(uid)
    # The 16K Env default leaves no headroom for the tool schemas: the
    # #28 turn's second request already sits ~60 tokens over its fold
    # budget, so a mid-turn fold eats a scripted step and the reply lands
    # as a hidden summary. Sibling journey seeds (27/30/31/33, wave-1)
    # already set their own window; 32K is the product default.
    store.settings_put(uid, {"context_window": 32768})
    # Match child server's UPLOAD_ROOT: honor TROUBADOUR_UPLOAD_ROOT when set (e.g. run_all.py),
    # otherwise tmp/uploads beside TROUBADOUR_SANDBOX_ROOT (tmp/sand).
    import os
    up_root = Path(os.environ.get("TROUBADOUR_UPLOAD_ROOT") or (Path(store._db_path).parent / "uploads"))
    (up_root / str(uid)).mkdir(parents=True, exist_ok=True)
    png_rel = f"{uid}/avatar.png"
    (up_root / png_rel).write_bytes(PNG_1X1)
    att_img = store.attachment_add(uid, main_chat, "avatar.png", "image/png", len(PNG_1X1), png_rel)

    html_bytes = (
        b"<!doctype html><html><body><h1>Sandboxed Card Doc</h1>"
        b"<script>window.top.__CARD_DOC_XSS=true; document.body.dataset.ran='1';</script>"
        b"<p>Static layout only.</p></body></html>"
    )
    html_rel = f"{uid}/report.html"
    (up_root / html_rel).write_bytes(html_bytes)
    att_html = store.attachment_add(uid, main_chat, "report.html", "text/html", len(html_bytes), html_rel)

    # Seed a saved card template so Settings -> Agent shows it
    store.card_template_save(uid, "release-status", {
        "version": 1,
        "title": "{{title}}",
        "components": [{"type": "stat", "label": "Status", "value": "{{status}}"}],
    }, description="Reusable release status layout")

    # Seed a rich card showcasing all 5 new declarative component types
    store.events_append(main_chat, "card", {
        "spec": {
            "version": 1,
            "title": "System Showcase",
            "size": "wide",
            "components": [
                {"type": "document", "source": "attachment", "id": att_html["id"], "title": "Embedded HTML", "height": 180},
                {"type": "code", "language": "bash", "code": "echo 'hello world'", "caption": "Example command"},
                {"type": "checklist", "items": [
                    {"text": "Sandboxed iframe", "done": True, "detail": "RAW_CSP enforced"},
                    {"text": "Pending benchmark", "done": False},
                ]},
                {"type": "timeline", "items": [
                    {"time": "09:00", "title": "Build started", "tone": "neutral"},
                    {"time": "09:02", "title": "Suite green", "tone": "success"},
                ]},
                {"type": "link", "label": "Docs", "url": "https://example.com/cards"},
            ],
        },
        "source": "issue-32",
    })
    seed.att_img_id = att_img["id"]
    seed.att_html_id = att_html["id"]


def main() -> int:
    test_unit_sandbox_limits_29()
    test_unit_cards_templates_32()

    # Build scripted steps dynamically after seed knows att_img_id (use attachment id 1!)
    steps = [
        {"tool_calls": [{"name": "identity.set", "arguments": json.dumps({"name": "Lyra", "avatar_attachment_id": 1})}]},
        {"content": "I updated my name to Lyra and set my new avatar!"},
    ]
    env = Env(seed=seed, steps=steps).start()
    shots = ROOT / "shots" / "issues_28_29_32"
    shots.mkdir(parents=True, exist_ok=True)
    try:
        # Verify RAW_CSP on served HTML document + /api/sandbox limits
        with env.session() as sess:
            raw_doc = sess.get(f"{env.base}/api/attachments/{seed.att_html_id}/raw?inline=1", timeout=10)
            csp = raw_doc.headers.get("content-security-policy", "")
            check("#32 document attachment carries RAW_CSP (sandbox; default-src 'none')",
                  raw_doc.status_code == 200 and "sandbox" in csp and "default-src 'none'" in csp, csp)
            sb = sess.get(f"{env.base}/api/sandbox", timeout=10).json()
            check("#29 GET /api/sandbox exposes effective limits",
                  isinstance(sb.get("limits"), dict) and sb["limits"].get("memory") == "" and sb["limits"].get("pids_limit") == 0, str(sb))

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
            page = ctx.new_page()
            csp_violations = []
            page.on("console", lambda m: csp_violations.append(m.text) if "Content Security Policy" in m.text else None)
            page.goto(env.base, wait_until="domcontentloaded")
            page.wait_for_selector(".chat-card", timeout=12000)

            # Verify #32 card components rendered + iframe sandboxed + script inert
            card_info = page.evaluate("""() => ({
              iframeSandbox: document.querySelector('.card__doc-frame')?.getAttribute('sandbox'),
              hasCode: !!document.querySelector('.card__code-body'),
              checks: document.querySelectorAll('.card__check-item').length,
              tl: document.querySelectorAll('.card__tl-item').length,
              linkHref: document.querySelector('.card__link')?.getAttribute('href'),
              xssRan: !!window.__CARD_DOC_XSS,
            })""")
            check("#32 all 5 new declarative components render and document iframe script is inert",
                  card_info["iframeSandbox"] == "" and card_info["hasCode"]
                  and card_info["checks"] == 2 and card_info["tl"] == 2
                  and card_info["linkHref"] == "https://example.com/cards"
                  and card_info["xssRan"] is False,
                  str(card_info))
            page.screenshot(path=str(shots / "card_showcase_1280_light.png"))

            # --- #28: Agent updates its own name & avatar live mid-chat WITHOUT reload ---
            page.evaluate("window.__noReload28 = true")
            box = page.locator(".composer__ta")
            box.fill("Please change your name to Lyra and use the avatar image.")
            box.press("Enter")
            page.get_by_text("I updated my name to Lyra", exact=False).wait_for(timeout=12000)
            # The name can repaint before the avatar request finishes. A broken
            # image also completes, so keep checking its natural width below.
            page.wait_for_function("""() =>
                document.querySelector('.avatar__name')?.textContent === 'Lyra' &&
                document.querySelector('.avatar__circle img')?.complete
            """, timeout=8000)
            av_state = page.evaluate("""() => {
              const img = document.querySelector('.avatar__circle img');
              const c = document.querySelector('.avatar__circle');
              const r = c ? c.getBoundingClientRect() : null;
              return {
                noReload: window.__noReload28 === true,
                name: document.querySelector('.avatar__name')?.textContent,
                aria: document.querySelector('.avatar')?.getAttribute('aria-label'),
                src: img?.getAttribute('src') || '',
                complete: img ? img.complete && img.naturalWidth > 0 : false,
                circular: r ? Math.abs(r.width - r.height) <= 1 : false,
              };
            }""")
            check("#28 agent identity.set repaints name + circular avatar live without reload",
                  av_state["noReload"] and av_state["name"] == "Lyra"
                  and "Lyra" in (av_state["aria"] or "")
                  and "/api/attachments/1/raw?inline=1" in av_state["src"]
                  and av_state["complete"] and av_state["circular"],
                  str(av_state))

            # Verify next system prompt uses new name "Lyra"
            from agentcore import prompts
            p_text = prompts.system(env.uid, env.store)
            check("#28 next system prompt uses updated name 'Lyra'", "Your name is Lyra." in p_text, p_text[:120])

            page.screenshot(path=str(shots / "avatar_lyra_1280_light.png"))

            # Verify narrow responsive circular avatar (375x812 & 812x375)
            for label, w, h, theme in (
                ("tablet", 768, 1024, "light"),
                ("phone_portrait", 375, 812, "dark"),
                ("phone_landscape", 812, 375, "light"),
            ):
                rctx = browser.new_context(viewport={"width": w, "height": h}, service_workers="block")
                rctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
                rctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
                rpg = rctx.new_page()
                rpg.goto(env.base, wait_until="domcontentloaded")
                rpg.wait_for_selector(".avatar__circle img", timeout=10000)
                sw = rpg.evaluate("document.documentElement.scrollWidth")
                circ = rpg.evaluate("""() => {
                  const r = document.querySelector('.avatar__circle').getBoundingClientRect();
                  return Math.abs(r.width - r.height) <= 1 && r.width >= 28;
                }""")
                check(f"responsive [{label} {w}x{h} {theme}] circular avatar & card zero overflow",
                      sw <= w and circ, f"scrollWidth={sw} circ={circ}")
                rpg.screenshot(path=str(shots / f"avatar_card_{label}_{theme}.png"))
                rctx.close()

            # Settings: owner sees Identity + Saved card templates, resets avatar to letter fallback
            page.locator(".sidebar__foot button", has_text="Settings").click()
            page.wait_for_selector(".settings-identity", timeout=10000)
            page.wait_for_selector(".settings-cards .invite-row", timeout=10000)
            page.locator(".settings-identity").scroll_into_view_if_needed()
            page.wait_for_timeout(150)
            page.screenshot(path=str(shots / "settings_identity_cards_1280_light.png"))
            page.locator(".settings-identity button", has_text="Reset avatar").click()
            page.wait_for_function("() => !document.querySelector('.avatar .avatar__circle img')", timeout=8000)
            letter = page.locator(".avatar .avatar__circle").text_content()
            check("#28 owner Reset avatar in Settings restores letter fallback immediately",
                  letter == "L", f"letter={letter!r}")

            # Delete saved card template in Settings
            page.locator(".settings-cards button", has_text="Delete").click()
            page.wait_for_function(
                "() => document.querySelector('.settings-cards')?.innerText.includes('No saved card templates yet')",
                timeout=8000,
            )
            check("#32 owner can delete saved card template in Settings", True)
            ctx.close()
            browser.close()
    finally:
        env.stop()

    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
