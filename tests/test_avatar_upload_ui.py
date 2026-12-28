"""gh #238 regression suite: POST /api/agent/avatar TypeError 500 crash.

The handler in server/access_routes.py was an ``async def`` awaiting
``uploads.save_upload(user_id, file)`` -- two args -- while save_upload is
a SYNC three-arg function ``(user_id, filename, stream)``. Every avatar
upload through Settings -> Agent therefore died with
``TypeError: save_upload() missing 1 required positional argument:
'stream'`` and an HTTP 500 ``{"detail":"internal error"}`` before a single
byte was written.

Two levels, one boot (standalone pattern of test_uploads_server.py /
test_uploads_ui.py):

* API: a valid PNG uploads (200 with ok/agent_avatar/url), the returned
  url serves the exact bytes inline, the attachment row and
  settings.agent_avatar land in the DB, and the file is on disk under
  TROUBADOUR_UPLOAD_ROOT. A .txt upload is refused 400 "avatar must be an
  image file" with ZERO leftover files and the avatar untouched. An
  unauthenticated POST stays 401 (auth unchanged).
* UI: a second account drives Settings -> Agent identity end to end --
  pick a PNG through the hidden file input, the 'Avatar updated' toast
  appears, Reset avatar is revealed, the header AND the settings preview
  show the decoded new avatar image, nothing overflows horizontally, and
  Reset avatar still restores the letter fallback. Screenshots at
  375x812 and 1280x800 in light and dark land in TB_UX_SHOTS.

Red semantics: every scenario is a guarded block, so the unpatched base
records FAIL lines (500 on the API calls, an 'internal error' toast and
a still-hidden Reset in the UI) instead of crashing before the TOTAL
footer. The server's stderr is captured when TB_SRV_LOG is set, so the
RED run also carries the real TypeError traceback. Negative controls:
the 401 and the initial hidden-Reset checks pass on the base too, and
the overflow check is layout-only -- the avatar state is what must go
red.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. No chat
turn runs, so no scripted LLM and no journey_kit dependency (and no
coverage.jsonl writes -- this is not a journeys suite).
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
from _boot import wait_up
from _png import PNG_1X1
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "8944")
BASE = f"http://127.0.0.1:{PORT}"
PASSWORD = "avatar-pass-1"
SHOTS = Path(os.environ.get("TB_UX_SHOTS") or "/tmp/evidence_238_shots")
SRV_LOG = os.environ.get("TB_SRV_LOG", "")
PNG = PNG_1X1
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), str(detail)[:200]))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{str(detail)[:140]}]" if detail else ""))


def decoded_width(image):
    # The circle can render before the attachment request completes.
    return image.evaluate(
        "async i => { try { await i.decode(); } catch { return 0; } "
        "return i.naturalWidth; }")


def write_stub(tmp: Path) -> Path:
    """Docker PATH stub answering the manager's lifecycle probes.

    ``inspect) running`` keeps ``ensure`` on its fast path; recipe copied
    from test_uploads_server.py. No turn runs in this suite, so the stub
    is cheap insurance rather than a requirement.
    """
    bin_dir = tmp / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'case "$1" in\n'
        '  inspect) echo running ;;\n'
        '  exec) cat >/dev/null; echo ok ;;\n'
        'esac\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def boot_server(tmp: Path):
    stub = write_stub(tmp)
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_UPLOAD_ROOT=str(tmp / "upl"),
               TROUBADOUR_MAX_UPLOAD_MB="1",
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1",
               TROUBADOUR_NIGHTLY_ENABLED="false")
    logf = open(SRV_LOG, "w") if SRV_LOG else subprocess.DEVNULL
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=logf, stderr=logf)
    wait_up(BASE)
    return srv, logf


def register(email: str) -> requests.Session:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": email, "password": PASSWORD}, timeout=10)
    assert r.status_code == 201, r.text[:120]
    return s


def upload_files(up_root: Path) -> list[Path]:
    return [p for p in up_root.rglob("*") if p.is_file()]


def run_api(s: requests.Session, dbs, up_root: Path, email: str) -> None:
    """API level: the crash, the happy path, the refusal, and the auth."""
    uid = dbs.get_user_by_email(email)["id"]
    r = s.post(f"{BASE}/api/agent/avatar",
               files={"file": ("avatar.png", PNG, "image/png")}, timeout=30)
    body = r.json() if r.headers.get("content-type", "").startswith(
        "application/json") else {}
    aid = body.get("agent_avatar") if r.status_code == 200 else None
    check("api: valid PNG upload -> 200 {ok, agent_avatar, url}",
          r.status_code == 200 and body.get("ok") is True
          and isinstance(aid, int) and aid > 0
          and body.get("url") == f"/api/attachments/{aid}/raw?inline=1",
          f"{r.status_code} {r.text[:100]}")

    g = s.get(f"{BASE}{body.get('url', '')}", timeout=10) if aid else None
    check("api: returned url serves the exact PNG bytes inline",
          g is not None and g.status_code == 200 and g.content == PNG
          and g.headers.get("content-type", "").startswith("image/png")
          and "inline" in g.headers.get("content-disposition", ""),
          f"{g.status_code if g else 'no id'} "
          f"{g.headers.get('content-type', '')[:40] if g else ''}")

    row = dbs.attachment_get(aid) if aid else None
    on_disk = bool(row) and (up_root / row["path"]).is_file()
    check("api: attachment row persisted (name/mime/size/path) + bytes on disk",
          row is not None and row["name"] == "avatar.png"
          and row["mime"] == "image/png" and row["size"] == len(PNG)
          and on_disk
          and (up_root / row["path"]).read_bytes() == PNG
          and len(upload_files(up_root)) == 1,
          f"row={row and {k: row[k] for k in ('name', 'mime', 'size', 'path')}}"
          f" files={len(upload_files(up_root))}")

    check("api: settings.agent_avatar now points at the row",
          aid is not None
          and dbs.settings_get(uid)["agent_avatar"] == aid,
          f"aid={aid} setting={dbs.settings_get(uid)['agent_avatar']}")

    before = len(upload_files(up_root))
    r = s.post(f"{BASE}/api/agent/avatar",
               files={"file": ("notes.txt", b"not an image", "text/plain")},
               timeout=30)
    detail = ""
    try:
        detail = r.json().get("detail", "")
    except ValueError:
        pass
    check("api: .txt -> 400 safe message, zero file leak, avatar unchanged",
          r.status_code == 400
          and "avatar must be an image" in detail
          and len(upload_files(up_root)) == before
          and dbs.settings_get(uid)["agent_avatar"] == aid,
          f"{r.status_code} {detail[:80]} files {before}->"
          f"{len(upload_files(up_root))}")

    denied = requests.Session().post(
        f"{BASE}/api/agent/avatar",
        files={"file": ("x.png", PNG, "image/png")}, timeout=10)
    check("control: unauthenticated POST stays 401 (auth untouched)",
          denied.status_code == 401, str(denied.status_code))


def run_ui(browser, s2: requests.Session, tmp: Path) -> None:
    """UI level: Settings -> Agent identity, end to end, on a clean account.

    ``browser`` belongs to the caller's already-running Playwright session
    -- opening a second session here is the "Sync API inside the asyncio
    loop" crash, and contexts come from the Browser, not the BrowserType.
    """
    me = s2.get(f"{BASE}/api/me", timeout=10).json()
    want_letter = (me.get("agent_name") or "Assistant").strip()[0].upper()
    cookie = s2.cookies.get("tb_session")
    avatar_path = tmp / "ui-avatar.png"
    avatar_path.write_bytes(PNG)

    def open_ctx(w, h, theme):
        ctx = browser.new_context(viewport={"width": w, "height": h},
                                  service_workers="block")
        ctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}');")
        ctx.add_cookies([{"name": "tb_session", "value": cookie,
                          "url": BASE}])
        pg = ctx.new_page()
        pg.goto(BASE, wait_until="domcontentloaded")
        # .avatar__circle, not .avatar__name: the header NAME is hidden at
        # phone widths, the circle is not (gh #28's mobile checks wait on
        # the circle for the same reason).
        pg.wait_for_selector(".avatar__circle", timeout=20000)
        return ctx, pg

    ctx, pg = open_ctx(1280, 800, "light")
    try:
        pg.evaluate("nav('settings')")
        pg.wait_for_selector(".settings-identity", timeout=10000)
        pg.locator(".settings-identity").scroll_into_view_if_needed()
        reset = pg.locator(".settings-identity button",
                           has_text="Reset avatar")
        check("ui: Settings -> Agent identity renders; Reset starts hidden"
              " (clean account)",
              pg.locator(".settings-identity button",
                         has_text="Upload avatar").count() == 1
              and reset.is_hidden(),
              f"reset_hidden={reset.is_hidden()}")

        statuses: list[int] = []
        pg.on("response", lambda r: statuses.append(r.status)
              if r.url.endswith("/api/agent/avatar") else None)
        pg.locator(".settings-identity input[type=file]").set_input_files(
            str(avatar_path))
        # Wait for the verdict toast -- success OR the crash message --
        # so the RED run fails fast and reports what the user saw.
        try:
            pg.wait_for_function(
                "() => { const t = document.querySelector('#toasts')"
                "?.textContent || ''; return t.includes('Avatar updated')"
                " || t.includes('internal error') || /HTTP \\d{3}/.test(t); }",
                timeout=8000)
        except Exception:  # noqa: BLE001 - the check below carries detail
            pass
        toast_text = pg.evaluate(
            "() => document.querySelector('#toasts')?.textContent || ''")
        errored = pg.locator(".toast--error").count() > 0
        check("ui: PNG pick -> 'Avatar updated' toast (no error toast)",
              "Avatar updated" in toast_text and not errored,
              f"toast={toast_text[:80]!r} error_toast={errored} "
              f"post_statuses={statuses}")

        aid = s2.get(f"{BASE}/api/me", timeout=10).json().get("agent_avatar")
        check("ui: Reset avatar revealed after the upload",
              aid is not None and not reset.is_hidden(),
              f"aid={aid} reset_hidden={reset.is_hidden()}")

        try:
            pg.wait_for_function(
                "a => { const i = document.querySelector('.avatar"
                " .avatar__circle img'); return !!i && i.src.includes"
                "('/api/attachments/' + a + '/raw'); }",
                arg=aid, timeout=6000)
        except Exception:  # noqa: BLE001
            pass
        header_img = pg.locator(".avatar .avatar__circle img")
        check("ui: header avatar is the new attachment and decodes",
              header_img.count() == 1 and decoded_width(header_img.first) >= 1,
              f"count={header_img.count()} aid={aid}")

        prev_img = pg.locator(".settings-identity .identity-preview img")
        check("ui: settings preview circle shows the image too",
              prev_img.count() == 1 and decoded_width(prev_img.first) >= 1,
              f"count={prev_img.count()}")

        pg.screenshot(path=str(SHOTS / "238_avatar_1280x800_light.png"))
        overflow = pg.evaluate(
            "document.scrollingElement.scrollWidth - window.innerWidth")
        check("control: no horizontal overflow after upload (1280 light)",
              overflow <= 0, f"overflow={overflow}px")

        # The same state on the remaining combos, each in its own context:
        # phone portrait light/dark and desktop dark.
        for label, w, h, theme in (("375x812", 375, 812, "light"),
                                   ("375x812", 375, 812, "dark"),
                                   ("1280x800", 1280, 800, "dark")):
            cctx = None
            try:
                cctx, cpg = open_ctx(w, h, theme)
                cpg.evaluate("nav('settings')")
                cpg.wait_for_selector(".settings-identity", timeout=10000)
                cpg.locator(".settings-identity").scroll_into_view_if_needed()
                img = cpg.locator(".avatar .avatar__circle img")
                ok = (img.count() == 1 and decoded_width(img.first) >= 1
                      and not cpg.locator(
                          ".settings-identity button",
                          has_text="Reset avatar").is_hidden()
                      and cpg.evaluate(
                          "document.scrollingElement.scrollWidth"
                          " - window.innerWidth") <= 0)
                cpg.screenshot(path=str(
                    SHOTS / f"238_avatar_{w}x{h}_{theme}.png"))
                check(f"ui combo [{label} {theme}]: header avatar decoded,"
                      f" Reset visible, no overflow", ok)
            except Exception as exc:  # noqa: BLE001
                check(f"ui combo [{label} {theme}] (exception)", False,
                      repr(exc)[:120])
            finally:
                if cctx is not None:
                    cctx.close()

        # The full loop closes: Reset restores the letter fallback and
        # hides itself again (the settings PUT path, unchanged by #238).
        if reset.is_hidden():
            check("ui: Reset click -> letter fallback, Reset hidden again",
                  False, "Reset avatar still hidden after the upload")
        else:
            reset.click()
            try:
                pg.wait_for_function(
                    "() => !document.querySelector('.avatar"
                    " .avatar__circle img')", timeout=8000)
            except Exception:  # noqa: BLE001
                pass
            letter = pg.locator(".avatar .avatar__circle").text_content()
            check("ui: Reset click -> letter fallback, Reset hidden again",
                  (letter or "").strip() == want_letter and reset.is_hidden(),
                  f"letter={letter!r} want={want_letter!r} "
                  f"reset_hidden={reset.is_hidden()}")
    except Exception as exc:  # noqa: BLE001 - report and fail the suite
        check("ui flow (exception)", False, repr(exc)[:160])
    finally:
        ctx.close()


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="tb-avatar-"))
    srv = logf = None
    try:
        srv, logf = boot_server(tmp)
        try:
            from server import db as dbmod
            dbs = dbmod.Store(str(tmp / "d.db"))
            up_root = tmp / "upl"
            api_email = f"avatar-api-{int(time.time())}@x.io"
            ui_email = f"avatar-ui-{int(time.time())}@x.io"
            s_api = register(api_email)
            run_api(s_api, dbs, up_root, api_email)
            s_ui = register(ui_email)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    args=["--no-sandbox", "--disable-dev-shm-usage"])
                try:
                    run_ui(browser, s_ui, tmp)
                finally:
                    browser.close()
        finally:
            srv.terminate()
            try:
                srv.wait(timeout=10)
            except subprocess.TimeoutExpired:
                srv.kill()
            if logf not in (None, subprocess.DEVNULL):
                logf.close()
    except Exception as exc:  # noqa: BLE001 - report and fail the suite
        check("suite ran", False, str(exc)[:160])
        if srv is not None:
            srv.kill()
        if logf not in (None, subprocess.DEVNULL):
            logf.close()
        return 1
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())