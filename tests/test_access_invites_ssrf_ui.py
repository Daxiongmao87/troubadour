"""Access roles, invite-only registration, opaque shared owner LLM, universal
SSRF guard (Option A), and sandboxctl network/runtime hardening.

Runs with strict production defaults (TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS=none,
TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS="") and captures 4-viewport responsive
screenshots across desktop, tablet, portrait phone, and landscape phone.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.journey_kit import free_port  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

# The Account creation select must show its whole selected policy label at
# every viewport and describe itself through the policy hint underneath.
SELECT_LABEL_FIT_JS = """sel => {
  const cs = getComputedStyle(sel);
  const canvas = document.createElement('canvas').getContext('2d');
  canvas.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
  const room = sel.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  const options = [...sel.options].map(o => ({
    value: o.value, text: o.textContent,
    width: +canvas.measureText(o.textContent).width.toFixed(2),
  }));
  const desc = sel.getAttribute('aria-describedby');
  const hint = desc ? document.getElementById(desc) : null;
  return {
    room: +room.toFixed(2),
    fits: options.every(o => o.width <= room),
    widest: options.reduce((a, b) => a.width >= b.width ? a : b),
    described: !!(hint && hint.textContent.trim()),
    hint: hint ? hint.textContent.trim() : '',
  };
}"""


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), str(detail)[:160]))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def test_unit_ssrf_and_sandbox() -> None:
    from agentcore import account_settings, client
    from sandboxctl.manager import SandboxManager
    from server import config

    # Universal SSRF guard: private IPs blocked even for owner when policy=none
    with patch.object(config, "ALLOW_PRIVATE_LLM_ENDPOINTS", "none"), \
         patch.object(config, "ALLOWED_PRIVATE_LLM_HOSTS", ()):
        check("unit: owner blocked from arbitrary private endpoints under default policy=none",
              not account_settings.can_use_private_endpoints("owner"))
        for bad in (
            "http://127.0.0.1:8099/v1",
            "http://localhost:11434/v1",
            "http://192.168.10.20:8000/v1",
            "http://10.20.0.14:8000/v1",
            "http://100.64.0.5:8000/v1",
            "http://169.254.169.254/latest/meta-data",
        ):
            blocked = False
            try:
                account_settings.check_public_endpoint(bad, resolve_required=False)
            except Exception:  # noqa: BLE001
                blocked = True
            check(f"unit: SSRF blocks {bad}", blocked)

        # client._post blocks private URL and always disables redirects
        err_hit = False
        try:
            client._post(
                {"base_url": "http://127.0.0.1:9/v1", "model": "m", "_block_private_llm": True},
                [{"role": "user", "content": "hi"}], None, False,
            )
        except client.LLMError:
            err_hit = True
        check("unit: client._post raises LLMError on private URL", err_hit)

        captured_kwargs = {}
        class _DummyResp:
            status_code = 200
            text = "{}"
            def json(self):
                return {}

        def _fake_post(*args, **kwargs):
            captured_kwargs.update(kwargs)
            return _DummyResp()

        with patch.object(client.requests, "post", side_effect=_fake_post):
            client._post(
                {"base_url": "https://1.1.1.1/v1", "model": "m", "_block_private_llm": False},
                [{"role": "user", "content": "hi"}], None, False,
            )
        check("unit: client._post disables HTTP redirects unconditionally (even when _block_private_llm=False)",
              captured_kwargs.get("allow_redirects") is False, str(captured_kwargs))

    # Explicit host allowlist permits only listed host/CIDR
    with patch.object(config, "ALLOW_PRIVATE_LLM_ENDPOINTS", "none"), \
         patch.object(config, "ALLOWED_PRIVATE_LLM_HOSTS", ("127.0.0.1", "192.168.50.0/24")):
        ok_127 = account_settings.check_public_endpoint("http://127.0.0.1:11434/v1") == "http://127.0.0.1:11434/v1"
        ok_cidr = account_settings.check_public_endpoint("http://192.168.50.12:8000/v1") == "http://192.168.50.12:8000/v1"
        blocked_other = False
        try:
            account_settings.check_public_endpoint("http://192.168.51.12:8000/v1")
        except Exception:  # noqa: BLE001
            blocked_other = True
        check("unit: TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS allows listed IP/CIDR and blocks others",
              ok_127 and ok_cidr and blocked_other)

    # SandboxManager flags: enable_icc=false, --runtime, --dns, --device /dev/net/tun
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

    tmp_sb = tempfile.mkdtemp(prefix="tbsb-unit-")
    mgr = SandboxManager(
        root=tmp_sb,
        disk_floor_gb=1,
        runtime="kata",
        dns=("1.1.1.1", "9.9.9.9"),
        allow_vpn=True,
        icc=False,
    )
    with patch("sandboxctl.manager.subprocess.run", side_effect=_fake_run), \
         patch.object(mgr, "_wait_ports", return_value={"novnc": 41234}):
        mgr.ensure(42)
    net_cmd = next((c for c in cmds if c[:3] == ["docker", "network", "create"]), [])
    run_cmd = next((c for c in cmds if c[:2] == ["docker", "run"]), [])
    check("unit: sandbox network sets enable_icc=false",
          "com.docker.network.bridge.enable_icc=false" in net_cmd, str(net_cmd))
    check("unit: sandbox run passes --runtime kata, --dns 1.1.1.1/9.9.9.9, and VPN tun flags",
          "--runtime" in run_cmd and "kata" in run_cmd
          and "--dns" in run_cmd and "1.1.1.1" in run_cmd and "9.9.9.9" in run_cmd
          and "/dev/net/tun" in run_cmd and "NET_ADMIN" in run_cmd,
          str(run_cmd))


def main() -> int:
    test_unit_ssrf_and_sandbox()

    tmp = Path(tempfile.mkdtemp(prefix="tbaccess-"))
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    db_path = str(tmp / "d.db")
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text("#!/usr/bin/env bash\nexit 0\n")
    (bin_dir / "docker").chmod(0o755)

    env = {k: v for k, v in os.environ.items() if not k.startswith("TROUBADOUR_")}
    env.update(
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        TROUBADOUR_ENV_FILE="",
        TROUBADOUR_PORT=str(port),
        TROUBADOUR_DB_PATH=db_path,
        TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
        TROUBADOUR_UPLOAD_ROOT=str(tmp / "up"),
        TROUBADOUR_SEARCH="off",
        TROUBADOUR_CRON_ENABLED="false",
        TROUBADOUR_NIGHTLY_ENABLED="false",
        TROUBADOUR_HEARTBEAT_ENABLED="false",
        TROUBADOUR_REGISTRATION="open",
        TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS="none",
        TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS="",
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "server.main"],
        cwd=str(ROOT), env=env,
        stdout=open(tmp / "server.log", "w"), stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"test server exited during startup (rc={proc.returncode})")
            try:
                if requests.get(f"{base}/healthz", timeout=1).ok:
                    break
            except requests.RequestException:
                pass
            time.sleep(0.2)
        else:
            raise TimeoutError("test server did not become ready in 60 seconds")

        shots = ROOT / "shots" / "access_review"
        shots.mkdir(parents=True, exist_ok=True)
        owner = requests.Session()
        r = owner.post(f"{base}/api/register", json={"email": "owner@e.dev", "password": "password-123"}, timeout=10)
        check("1. first account registers and becomes owner", r.status_code in (200, 201), str(r.status_code))
        me_o = owner.get(f"{base}/api/me", timeout=10).json()
        check("1b. /api/me reports owner role", me_o.get("role") == "owner" and me_o.get("is_owner") is True, str(me_o))

        # Universal SSRF check: even owner is blocked from private IPs under default policy=none
        for bad in ("http://127.0.0.1:8099/v1", "http://192.168.10.20:8000/v1", "http://10.20.0.14:8000/v1"):
            rr = owner.put(f"{base}/api/settings", json={"base_url": bad, "model": "m"}, timeout=10)
            check(f"2. owner PUT /api/settings blocks private URL {bad}", rr.status_code == 400, rr.text)

        # Owner saves a public endpoint and opts in to share it read-only
        SECRET_URL = "https://1.1.1.1/v1"
        SECRET_MODEL = "secret-owner-model-xyz"
        SECRET_KEY = "sk-owner-secret-999"
        r = owner.put(
            f"{base}/api/settings",
            json={"base_url": SECRET_URL, "model": SECRET_MODEL, "api_key": SECRET_KEY},
            timeout=10,
        )
        check("3. owner saves public model endpoint", r.status_code == 200, r.text)

        r = owner.put(
            f"{base}/api/access/config",
            json={"registration_mode": "invite-owner", "share_owner_endpoint": True},
            timeout=10,
        )
        check("4. owner sets invite-owner mode and enables opaque endpoint sharing",
              r.status_code == 200 and r.json().get("registration_mode") == "invite-owner"
              and r.json().get("share_owner_endpoint") is True, r.text)

        # Uninvited registration is blocked
        stranger = requests.Session()
        r = stranger.post(f"{base}/api/register", json={"email": "stranger@e.dev", "password": "password-123"}, timeout=10)
        check("5. uninvited registration blocked in invite-owner mode", r.status_code == 403, r.text)

        # Owner creates single-use invite + revocable invite
        inv1 = owner.post(f"{base}/api/invites", json={"label": "Joe", "max_uses": 1, "expires_hours": 24}, timeout=10)
        check("6. owner creates single-use invite", inv1.status_code in (200, 201) and bool(inv1.json().get("token")), inv1.text)
        tok1 = inv1.json()["token"]

        inv2 = owner.post(f"{base}/api/invites", json={"label": "Revoked guest", "max_uses": 1, "expires_hours": 24}, timeout=10)
        tok2 = inv2.json()["token"]
        inv2_id = inv2.json()["invite"]["id"]
        rev = owner.delete(f"{base}/api/invites/{inv2_id}", timeout=10)
        check("6b. owner revokes invite", rev.status_code == 200)
        insp_rev = requests.get(f"{base}/api/auth/registration", params={"invite": tok2}, timeout=10).json()
        check("6c. revoked invite reports reason=revoked",
              insp_rev.get("invite_valid") is False
              and "revoked" in str(insp_rev.get("invite_reason", "")).lower(), str(insp_rev))

        # Browser UI verification: invitee opens /#invite=<tok1>, registers, lands on chat (no false Connect a model banner)
        owner_cookie = owner.cookies.get("tb_session")
        with sync_playwright() as pw:
            browser = pw.chromium.launch()

            # Invitee signup flow via /#invite=<tok1>
            ctx = browser.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
            page = ctx.new_page()
            page.goto(f"{base}/#invite={tok1}", wait_until="domcontentloaded")
            page.wait_for_selector(".auth__error:not([hidden])", timeout=10000)
            auth_txt = page.locator(".auth__card").inner_text()
            check("7. /#invite=<token> auto-opens Create account with invite banner",
                  "Joe" in auth_txt and "You were invited" in auth_txt, auth_txt[:160])
            page.screenshot(path=str(shots / "invite_signup_1280_light.png"))
            page.fill(".auth__card input[type='email']", "joe@e.dev")
            page.fill(".auth__card input[type='password']", "password-123")
            page.click(".auth__card button[type='submit']")
            page.wait_for_selector(".tab[data-tab='chat']", timeout=12000)
            joe_cookie = next(c["value"] for c in ctx.cookies() if c["name"] == "tb_session")
            ctx.close()

            # Check Joe's API responses NEVER leak owner's URL, model, or key!
            joe = requests.Session()
            joe.cookies.set("tb_session", joe_cookie)
            me_j = joe.get(f"{base}/api/me", timeout=10).json()
            set_j = joe.get(f"{base}/api/settings", timeout=10).json()
            acc_j = joe.get(f"{base}/api/access/config", timeout=10).json()
            blob = f"{me_j} {set_j} {acc_j}"
            check("8. invited user is member using opaque shared model",
                  me_j.get("role") == "member" and me_j.get("is_owner") is False
                  and set_j.get("using_shared_endpoint") is True
                  and set_j.get("shared_endpoint_available") is True, str(set_j))
            check("8b. ZERO leak of owner's base_url, model, or api_key to member",
                  SECRET_URL not in blob and SECRET_MODEL not in blob and SECRET_KEY not in blob
                  and set_j.get("base_url") == "" and set_j.get("model") == "",
                  blob[:200])

            # Single-use token is now exhausted
            r_dup = requests.post(f"{base}/api/register",
                                  json={"email": "dup@e.dev", "password": "password-123", "invite": tok1}, timeout=10)
            check("9. single-use invite cannot be reused", r_dup.status_code == 403, r_dup.text)

            # Member cannot change access config or create invites in invite-owner mode
            check("10. member cannot edit access config",
                  joe.put(f"{base}/api/access/config", json={"registration_mode": "open"}, timeout=10).status_code == 403)
            check("10b. member cannot create invites in invite-owner mode",
                  joe.post(f"{base}/api/invites", json={"label": "Sneaky"}, timeout=10).status_code == 403)

            # Member SSRF blocked; public override works; clearing returns to shared model
            check("11. member private URL blocked",
                  joe.put(f"{base}/api/settings", json={"base_url": "http://10.20.0.14:8000/v1", "model": "x"},
                          timeout=10).status_code == 400)
            check("11b. member public override succeeds and leaves shared mode",
                  joe.put(f"{base}/api/settings", json={"base_url": "https://9.9.9.9/v1", "model": "joe-model"},
                          timeout=10).status_code == 200
                  and joe.get(f"{base}/api/settings", timeout=10).json().get("using_shared_endpoint") is False)
            check("11c. clearing member override returns to opaque shared model",
                  joe.put(f"{base}/api/settings", json={"base_url": "", "model": ""}, timeout=10).status_code == 200
                  and joe.get(f"{base}/api/settings", timeout=10).json().get("using_shared_endpoint") is True)

            # invite-user mode lets member create invites; closed mode blocks even valid invite
            owner.put(f"{base}/api/access/config", json={"registration_mode": "invite-user"}, timeout=10)
            inv_m = joe.post(f"{base}/api/invites", json={"label": "Friend of Joe", "max_uses": 1}, timeout=10)
            check("12. member can create invite in invite-user mode", inv_m.status_code in (200, 201), inv_m.text)
            owner.put(f"{base}/api/access/config", json={"registration_mode": "closed"}, timeout=10)
            r_closed = requests.post(
                f"{base}/api/register",
                json={"email": "late@e.dev", "password": "password-123", "invite": inv_m.json()["token"]},
                timeout=10,
            )
            check("12b. closed mode blocks registration even with invite token", r_closed.status_code == 403)
            # Switch back to invite-owner for visual QA
            owner.put(f"{base}/api/access/config", json={"registration_mode": "invite-owner"}, timeout=10)

            # 4-viewport responsive visual QA (desktop, tablet, portrait phone, landscape phone)
            viewports = [
                ("desktop", 1280, 800, "light"),
                ("desktop", 1280, 800, "dark"),
                ("tablet", 768, 1024, "light"),
                ("phone_portrait", 375, 812, "light"),
                ("phone_portrait", 375, 812, "dark"),
                ("phone_landscape", 812, 375, "light"),
            ]
            def open_settings(pg, width):
                if width < 1024:
                    pg.wait_for_selector(".hamburger", timeout=12000)
                    pg.locator(".hamburger").click()
                pg.locator(".sidebar__foot button", has_text="Settings").click()

            for label, w, h, theme in viewports:
                # Owner Settings -> Access & invites
                octx = browser.new_context(viewport={"width": w, "height": h}, service_workers="block")
                octx.add_cookies([{"name": "tb_session", "value": owner_cookie, "url": base}])
                octx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
                opg = octx.new_page()
                opg.goto(base, wait_until="domcontentloaded")
                open_settings(opg, w)
                opg.wait_for_selector("#set-reg-mode", timeout=10000)
                opg.locator(".settings-access").scroll_into_view_if_needed()
                sw = opg.evaluate("document.documentElement.scrollWidth")
                check(f"13. [{label} {w}x{h} {theme}] owner Access & invites no horizontal overflow",
                      sw <= w, f"scrollWidth={sw}")
                reg = opg.locator("#set-reg-mode").evaluate(SELECT_LABEL_FIT_JS)
                check(f"13a. [{label} {w}x{h} {theme}] account-creation labels fit and hint is described",
                      reg["fits"] and reg["described"],
                      f"widest={reg['widest']['width']}px room={reg['room']}px "
                      f"described={reg['described']}")
                opg.screenshot(path=str(shots / f"owner_access_{label}_{theme}.png"))
                octx.close()

                # Member Settings -> Model (opaque shared banner visible, zero owner secrets)
                jctx = browser.new_context(viewport={"width": w, "height": h}, service_workers="block")
                jctx.add_cookies([{"name": "tb_session", "value": joe_cookie, "url": base}])
                jctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
                jpg = jctx.new_page()
                jpg.goto(base, wait_until="domcontentloaded")
                open_settings(jpg, w)
                jpg.wait_for_selector(".shared-llm-banner", timeout=10000)
                page_txt = jpg.locator(".settings-body").inner_text()
                sw = jpg.evaluate("document.documentElement.scrollWidth")
                check(f"14. [{label} {w}x{h} {theme}] member shared banner opaque & no overflow",
                      sw <= w and "shared model" in page_txt.lower()
                      and SECRET_URL not in page_txt and SECRET_MODEL not in page_txt,
                      f"scrollWidth={sw}")
                if label in ("desktop", "phone_portrait", "phone_landscape"):
                    jpg.screenshot(path=str(shots / f"member_shared_{label}_{theme}.png"))
                jctx.close()

            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
