"""Walk docs/journeys/J13-android-app.json on a real Android 14 emulator.

    python3 android/qa/j13_check.py APK_DIR SHOTS_DIR

APK_DIR holds troubadour.apk + build.json from scripts/build_android.sh run
with TB_ANDROID_WEBVIEW_DEBUG=1 (so DevTools can drive the WebView; never ship
such a build). Needs Docker, KVM, the images troubadour-android-build:1 and
troubadour-android-emu:1 (docker build -f android/qa/emulator.Dockerfile), and
the repo's test dependencies (Playwright). Ports 18971-18974 must be free, and
9222 unless the emulator container is already running: the walk refuses to start
otherwise, because a server left over from another run would answer for this one.

Native screens are driven with uiautomator, the web part with DevTools. Every
J13 edge gets a verdict: pass | fail | not-run (with the reason). Screenshots
land in SHOTS_DIR, never in the repo. The emulator reaches this host as
10.0.2.2, over plain http -- the case a browser service worker cannot cover --
and over https for the edges that ask for it (https_setup.py).
"""
from __future__ import annotations

import http.server
import json
import os
import re
import socketserver
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from functools import partial
from pathlib import Path
from urllib.parse import quote

import apk_offer
import free_ports
import https_setup
import notice_targets
import reply_notice
import round_prose
from cdp import Page
from browser_tap import center, hide_keyboard, reset_setup, tap_point

REPO = Path(__file__).resolve().parents[2]
APKDIR = Path(sys.argv[1]).resolve()
SHOTS = Path(sys.argv[2]).resolve()
SHOTS.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(REPO / "tests"))
os.chdir(REPO)

EMU, PKG = "tb-emu", "org.troubadour.app"
A_PORT, OTHER_PORT, B_PORT = 18971, 18972, 18973
DEVTOOLS_PORT = 9222
A = f"http://10.0.2.2:{A_PORT}"
B = f"http://10.0.2.2:{B_PORT}"
JOURNEY = json.loads((REPO / "docs/journeys/J13-android-app.json").read_text())
VERDICT: dict[str, tuple[str, str]] = {e["id"]: ("not-run", "not reached")
                                       for e in JOURNEY["edges"]}


def edge(eid: str, ok: bool, detail: str = "") -> None:
    VERDICT[f"J13-{eid}"] = ("pass" if ok else "fail", str(detail)[:200])
    print(f"{'PASS' if ok else 'FAIL'} J13-{eid} {str(detail)[:160]}", flush=True)


def not_run(eid: str, why: str) -> None:
    VERDICT[f"J13-{eid}"] = ("not-run", why)


# ---------------------------------------------------------------- device
def adb(*args, timeout=120) -> str:
    """adb inside the emulator container. On a loaded host the emulator
    sometimes drops offline for a few seconds; wait and retry instead of
    losing the run."""
    out = ""
    for attempt in range(4):
        r = subprocess.run(["docker", "exec", EMU, "adb", *args],
                           capture_output=True, text=True, timeout=timeout)
        out = (r.stdout or "").strip()
        if "device offline" not in (r.stderr or "") and "no devices" not in (r.stderr or ""):
            return out
        time.sleep(6)
    return out


def shot(name: str) -> None:
    # The emulator renders in software: a frame taken the instant after an
    # action can be the one before it. Settle first, then capture.
    time.sleep(2.0)
    png = subprocess.run(["docker", "exec", EMU, "adb", "exec-out", "screencap", "-p"],
                         capture_output=True, timeout=60).stdout
    (SHOTS / f"{name}.png").write_bytes(png)


def ui() -> ET.Element:
    for _ in range(5):
        adb("shell", "uiautomator", "dump", "/sdcard/ui.xml")
        xml = adb("shell", "cat", "/sdcard/ui.xml")
        if xml.startswith("<?xml"):
            return ET.fromstring(xml)
        time.sleep(1)
    return ET.fromstring("<hierarchy/>")


def node(rid: str, root: ET.Element | None = None):
    root = root if root is not None else ui()
    for n in root.iter("node"):
        if n.get("resource-id") == f"{PKG}:id/{rid}":
            return n
    return None


def height(n) -> int:
    _, y1, _, y2 = map(int, re.findall(r"\d+", n.get("bounds")))
    return y2 - y1


def tap(rid: str) -> bool:
    n = node(rid)
    if n is None:
        return False
    adb("shell", "input", "tap", *map(str, center(n)))
    return True


def text_of(rid: str) -> str:
    n = node(rid)
    return n.get("text", "") if n is not None else ""


def wait(fn, timeout=30.0, step=1.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return fn()


def enter_address(value: str) -> None:
    tap("address")
    adb("shell", "input", "keyevent", "KEYCODE_MOVE_END")
    adb("shell", "input", "keyevent", *(["67"] * 80))
    adb("shell", "input", "text", value.replace(" ", "%s"))


def on_setup() -> bool:
    return node("address") is not None


def resumed() -> str:
    """The activity in front, as package/.Activity ("" when none)."""
    acts = adb("shell", "dumpsys", "activity", "activities")
    m = re.search(r"topResumedActivity=ActivityRecord\{\S+ \S+ (\S+)", acts)
    return m.group(1) if m else ""


def launch(*extra) -> None:
    adb("shell", "am", "start", "-n", f"{PKG}/.MainActivity", *extra)
    time.sleep(5)


def restart_app() -> None:
    adb("shell", "am", "force-stop", PKG)
    launch()


def connect_http(addr: str) -> bool:
    """Setup screen -> address -> Connect -> http warning -> Use anyway."""
    enter_address(addr)
    tap("connect")
    if not wait(lambda: node("http_use") is not None, 30):
        return False
    tap("http_use")
    return bool(wait(lambda: not on_setup(), 20))


# Both notification segments (J13-E16 and gh #70's E28/E29) observe the same
# two things, so the observers live with that subject in reply_notice.py. This
# file was at 999 of the 1,000-line ceiling; the split is the seam, not a
# workaround -- nothing here reads the shade or the job log any more.
notif_titles = partial(reply_notice.notif_titles, adb)
run_job = partial(reply_notice.run_job, adb, PKG)


# ---------------------------------------------------------------- webview
def cdp(pw=None) -> "Page":
    """Attach to the app's WebView page (android/qa/cdp.py explains why not
    Playwright's browser-level attach)."""
    pid = wait(lambda: adb("shell", "pidof", PKG), 30)
    adb("forward", "--remove-all")
    return Page(DEVTOOLS_PORT, timeout=40, forward=partial(
        adb, "forward", f"tcp:{DEVTOOLS_PORT}", f"localabstract:webview_devtools_remote_{pid}"))


def has(page, selector, timeout=30000) -> bool:
    return page.has(selector, timeout / 1000)


def app_ready(page, timeout=40) -> bool:
    """The web app's globals exist (it has finished loading its scripts)."""
    return page.wait_for("typeof nav === 'function' && typeof state === 'object'", timeout)


def sign_in(page, env) -> bool:
    if not has(page, "#auth-email"):
        return False
    page.fill("#auth-email", env.email)
    page.fill("#auth-pass", env.password)
    page.click("button[type=submit]")
    return has(page, ".composer__ta", 60000)


def server_log(env) -> str:
    return (Path(env.tmp) / "server.log").read_text(errors="replace")


def static_hits(env, mark: int) -> list[str]:
    return re.findall(r'"GET (/(?:index\.html)?|/[\w./-]+\.(?:js|css)) HTTP',
                      server_log(env)[mark:])


# ---------------------------------------------------------------- servers
class NotTroubadour(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = b"<html><title>router</title></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main() -> int:
    free_ports.require((A_PORT, OTHER_PORT, B_PORT, https_setup.PORT,
                        *(() if free_ports.running(EMU) else (DEVTOOLS_PORT,))))
    from journey_kit import Env

    os.environ["TROUBADOUR_ANDROID_DIR"] = str(APKDIR)
    env = Env(email="phone@e.dev", steps=[{"role": "assistant", "content": "Lima."}])
    env.port, env.base = A_PORT, f"http://127.0.0.1:{A_PORT}"
    env.start()
    os.environ["TROUBADOUR_ANDROID_DIR"] = str(SHOTS / "server-b-android")
    env_b = Env(email="b@e.dev")
    env_b.port, env_b.base = B_PORT, f"http://127.0.0.1:{B_PORT}"
    env_b.start()
    other = socketserver.TCPServer(("0.0.0.0", OTHER_PORT), NotTroubadour)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    uid = env.store._conn.execute("SELECT id FROM users WHERE email = ?",
                                  (env.email,)).fetchone()[0]
    env.store.feed_add(uid, "post", "A card seen while online", "body")
    rec = json.loads((APKDIR / "build.json").read_text())

    reuse = os.environ.get("J13_KEEP") == "1" and free_ports.running(EMU)
    if not reuse:
        subprocess.run(["docker", "rm", "-f", EMU], capture_output=True)
        subprocess.run(["docker", "run", "-d", "--name", EMU, "--network", "host",
                        "--device", "/dev/kvm", "--group-add",
                        str(os.stat("/dev/kvm").st_gid), "-u", f"{os.getuid()}:{os.getgid()}",
                        "-e", "HOME=/root", "-v", f"{APKDIR}:/apk:ro",
                        "troubadour-android-emu:1", "emulator", "-avd", "t", "-no-window",
                        "-no-audio", "-no-snapshot", "-no-boot-anim",
                        "-gpu", "swiftshader_indirect", "-memory", "3072"], check=True)
    try:
        t0 = time.time()
        while adb("shell", "getprop", "sys.boot_completed", timeout=30) != "1":
            running = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", EMU],
                                     capture_output=True, text=True).stdout.strip()
            if running != "true" or time.time() - t0 > 900:
                raise RuntimeError("the emulator did not boot")
            time.sleep(5)
        print("booted in", int(time.time() - t0), "s", flush=True)
        for k in ("window_animation_scale", "transition_animation_scale",
                  "animator_duration_scale"):
            adb("shell", "settings", "put", "global", k, "0")
        adb("shell", "svc power stayon true; settings put system screen_off_timeout 1800000")
        # Play Services restarts itself once on a new emulator, and Android then
        # kills every app holding its font provider: ours, for 35 s after a start.
        print(adb("shell", "su", "0", "pm", "disable",
                  "com.google.android.gms/.fonts.provider.FontsProvider"), flush=True)
        adb("shell", "pm", "uninstall", PKG)
        print(adb("install", "-r", "/apk/troubadour.apk", timeout=300), flush=True)
        dpi = int(adb("shell", "wm", "density").split()[-1] or 420)
        min_px = round(48 * dpi / 160)
        meta: dict = {}

        def reset_app() -> None:
            """Back to first launch, notifications allowed."""
            reset_setup(adb, wait, resumed, on_setup, PKG)

        def signed_in():
            """First launch -> set up against server A -> signed in."""
            reset_app()
            assert connect_http(A), "could not connect to server A from setup"
            page = cdp()
            assert sign_in(page, env), "could not sign in"
            time.sleep(5)       # the app writes its session to disk every 3 s while in front
            return page

        tls = https_setup.Https(EMU, A_PORT, adb=adb, wait=wait, ui=ui, node=node, tap=tap,
                                shot=shot, cdp=cdp, has=has, on_setup=on_setup, run_job=run_job,
                                enter_address=enter_address, reset_app=reset_app,
                                notif_titles=notif_titles)

        # ---------------------------------------------- S1: the setup screen
        def seg_setup():
            reset_app()
            root = ui()
            addr, conn = node("address", root), node("connect", root)
            shot("V01_first_run")
            meta["first_ok"] = addr is not None and conn is not None
            meta["sizes_ok"] = meta["first_ok"] and height(addr) >= min_px - 1 \
                and height(conn) >= min_px - 1
            meta["focused_first"] = meta["first_ok"] and addr.get("focused") == "true"
            # what a screen reader has to announce: every control that can be
            # activated or focused carries a name (text, hint or description)
            unnamed = [n.get("class") for n in root.iter("node")
                       if n.get("package") == PKG
                       and (n.get("clickable") == "true" or n.get("focusable") == "true")
                       and not (n.get("class") or "").endswith("ScrollView")   # a container is not announced
                       and not (n.get("text") or n.get("content-desc"))]
            meta["named_ok"] = not unnamed
            meta["unnamed"] = unnamed
            enter_address("my server")
            tap("connect")
            msg = wait(lambda: text_of("message"), 10)
            edge("E03", "not a web address" in msg, msg)
            shot("E03_not_an_address")
            enter_address("http://10.0.2.2:1")
            tap("connect")
            msg = wait(lambda: "Nothing answered" in text_of("message") and text_of("message"), 30)
            edge("E04", bool(msg) and "http://10.0.2.2:1" in msg, msg)
            shot("E04_no_answer")
            enter_address(f"http://10.0.2.2:{OTHER_PORT}")
            tap("connect")
            msg = wait(lambda: "not a Troubadour server" in text_of("message") and text_of("message"), 30)
            edge("E05", bool(msg), msg)
            shot("E05_not_troubadour")
            enter_address(A)
            tap("connect")
            warned = wait(lambda: node("http_use") is not None, 30)
            msg = text_of("message")
            shot("E06_http_warning")
            edge("E06", bool(warned) and "does not encrypt" in msg, msg)
            tap("http_back")
            back_ok = wait(lambda: node("connect") is not None and node("http_use") is None, 10)
            still = text_of("address")
            shot("E08_address_kept")
            restart_app()
            edge("E08", bool(back_ok) and still == A and on_setup(),
                 f"address kept={still!r}, setup again after restart={on_setup()}")

        # ---------------------------------------------- S2: connect, sign in, server down, change server
        def seg_connect():
            tls.trust()
            reset_app()
            enter_address(https_setup.ADDRESS)
            ok, seen, page = tls.connect("E01")
            signin = has(page, "#auth-email")
            shot("E01_https_sign_in")
            edge("E01", ok and signin, f"refused while untrusted; then {seen}")
            edge("E02", ok and signin, "the server answered and its sign-in page loaded")
            page.close()
            reset_app()
            ok = connect_http(A)
            page = cdp()
            signin = has(page, "#auth-email")
            change_link = page.count(".auth__card a[href='troubadour://setup']") == 1
            shot("E07_sign_in")
            edge("E07", ok and signin and change_link, f"sign-in={signin} change-link={change_link}")
            page.close()
            env.outage()
            adb("shell", "am", "force-stop", PKG)
            launch()
            page = cdp()
            txt = page.text(".auth__card") if has(page, ".auth__card") else ""
            shot("E13_unreachable_nothing_saved")
            edge("E13", "reach your Troubadour server" in txt and A in txt
                 and page.count(".auth__card button:enabled:has-text('Retry')") == 1
                 and "Change server" in txt and not page.count(".auth__card form"), txt[:160])
            page.click(".auth__card a[href='troubadour://setup']")
            page.close()
            on = wait(on_setup, 15)
            shot("E14_change_server")
            edge("E14", bool(on) and text_of("address") == A, f"address={text_of('address')!r}")
            env.recover()
            connect_http(A)
            mark = len(server_log(env))
            page = cdp()
            signed = sign_in(page, env)
            time.sleep(3)
            hits = static_hits(env, mark)
            shot("E09_shell")
            edge("E09", signed and hits == [], f"signed_in={signed} static_from_server={hits[:4]}")
            page.close()

        # ---------------------------------------------- S3: offline on http, the outbox
        def seg_offline():
            page = signed_in()
            page.click(".tab[data-tab='feed']")
            has(page, ".feed-title")
            page.click(".tab[data-tab='chat']")
            time.sleep(1.5)
            page.close()
            env.outage()
            adb("shell", "am", "force-stop", PKG)
            launch()
            page = cdp()
            drew = has(page, ".composer__ta", 60000)
            time.sleep(3)
            line = page.evaluate("(document.getElementById('conn-banner')||{}).textContent||''")
            t_click = time.time()
            page.click(".tab[data-tab='feed']")
            feed = has(page, ".feed-title:has-text('A card seen while online')", 45000)
            took = time.time() - t_click
            time.sleep(1)
            shot("E10_offline_http")
            # saved data has to appear promptly: this app exists for bad connections
            edge("E10", drew and "offline" in line and feed and took <= 12,
                 f"drew={drew} line={line!r} feed={feed} saved Feed took {took:.1f}s (limit 12s)")
            page.click(".tab[data-tab='chat']")
            has(page, ".composer__ta")
            page.fill(".composer__ta", "sent from the phone offline")
            page.press_enter()
            waiting = has(page, ".queued-row--offline", 10000)
            time.sleep(1)
            shot("E11_outbox")
            page.close()
            restart_app()
            page = cdp()
            kept = has(page, ".queued-row--offline", 60000)
            shot("E11_after_restart")
            edge("E11", waiting and kept, f"pending row waiting={waiting}, still there after closing the app={kept}")
            env.recover()           # nothing tells the page: it has to notice and send by itself
            sent = has(page, ".bubble--user:has-text('sent from the phone offline')", 120000)
            time.sleep(4)
            copies = page.count(".bubble--user:has-text('sent from the phone offline')")
            pending = page.count(".queued-row:has-text('sent from the phone offline')")
            shot("E12_delivered")
            edge("E12", sent and copies == 1 and pending == 0,
                 f"delivered={sent} copies={copies} pending={pending}")
            page.close()

        # ---------------------------------------------- S4: notifications, session ended
        def seg_notify():
            page = signed_in()
            page.close()
            adb("shell", "input", "keyevent", "3")          # home: the app pauses and saves its session
            time.sleep(3)
            run_job()
            first = notif_titles()
            env.store.feed_add(uid, "needs_you", "Approval needed: shell",
                               "Your agent wants to run a command.", important=True)
            log = run_job()
            got = wait(lambda: "Approval needed: shell" in notif_titles(), 30, 3)
            adb("shell", "cmd", "statusbar", "expand-notifications")
            time.sleep(3)
            shot("E16_notification")
            edge("E16", bool(got) and "Approval needed: shell" not in first,
                 f"first look posted {first}; job: {log[-200:]!r}")
            helpers = dict(env=env, uid=uid, edge=edge, shot=shot, ui=ui, center=center,
                           cdp=cdp, adb=adb, pkg=PKG, launch=launch, run_job=run_job)
            notice_targets.run(helpers, "Approval needed: shell")
            # gh #70: its own module, and its own subject. See reply_notice.py.
            reply_notice.run(helpers)
            # the session ends on the server
            env.store._conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
            env.store._conn.commit()
            adb("shell", "input", "keyevent", "3")
            time.sleep(1)
            run_job()
            run_job()
            told = notif_titles().count("Sign in to Troubadour")
            adb("shell", "am", "force-stop", PKG)
            launch()
            page = cdp()
            back = has(page, "#auth-email")
            shot("E15_session_ended")
            edge("E15", back and told == 1, f"sign-in={back} notices={told}")
            page.close()

        # ---------------------------------------------- S5: updates and changing servers
        def seg_updates():
            tls.trust()
            page = signed_in()
            page.close()
            before = "First server, before" in https_setup.notices(tls.h, [(env, "First server, before")])
            # A newer APK is a higher version code (#43 ignores web_build alone).
            newer = dict(rec, web_build="f" * 16,
                         version_code=int(rec.get("version_code") or 0) + 1)
            (APKDIR / "build.json").write_text(json.dumps(newer))
            restart_app()
            page = cdp()
            # #43: a navbar glyph with a dot, whose tap opens the offer; the tap
            # is part of the edge. Only a shown button counts: the dot is always
            # in the DOM, and the button carries [hidden] when nothing installs.
            dot = ".header__update-btn[data-update-kind=app]:not([hidden]) .header__update-dot"
            apk_offer.check(page, dot, has, shot, edge)
            page.close()
            (APKDIR / "build.json").write_text(json.dumps(dict(rec, web_build="f" * 16,
                                                               signer="f" * 16)))
            restart_app()
            page = cdp()
            has(page, ".composer__ta")
            app_ready(page)
            time.sleep(3)
            # Control: a foreign-signed build must offer no way to install over
            # it. (#43 removed the .app-offer banner, so asserting its absence
            # proves nothing; the shipped contract is "no install action".)
            no_dot = page.count(dot) == 0
            assert page.count(".composer__ta") == 1, "the app lost its session (not signed in)"
            page.evaluate("nav('settings')")
            has(page, ".settings-android .android-app__cmd")
            # cdp.py splits a selector list on commas, each part css:has-text.
            offers = page.count(
                ".settings-android a:has-text('Update the app'),"
                " .settings-android button:has-text('Update the app')")
            no_offer = no_dot and offers == 0
            txt = page.text(".settings-android")
            # What the page itself concluded, so a failure names its cause.
            seen = page.evaluate(
                "api('/api/android').then(i => { const m = nativeAppMeta() || {};"
                " return 'state=' + compareApkUpdate(i) + ' server_signer=' + i.signer"
                " + ' app_signer=' + (m.signer || '') + ' code=' + i.version_code"
                " + '/' + (m.versionCode || 0) }).catch(e => 'api failed: ' + e)")
            page.evaluate("document.querySelector('.settings-android').scrollIntoView()")
            time.sleep(1)
            shot("E19_foreign_key")
            hint = txt[txt.find("This server offers"):][:220] if "This server offers" in txt else txt[-220:]
            edge("E19", no_offer and "different server" in txt,
                 f"dot={not no_dot} update_actions={offers} {seen} | {hint}")
            (APKDIR / "build.json").write_text(json.dumps(rec))
            page.click(".settings-android a[href='troubadour://setup']")
            page.close()
            on = wait(lambda: on_setup() and text_of("address") == A, 15)
            shot("E20_current_address")
            edge("E20", bool(on), f"address={text_of('address')!r}")
            tls.upstream = B_PORT
            enter_address(https_setup.ADDRESS)
            ok, seen, page = tls.connect("E21")
            shot("E21_other_server")
            on_b = ok and sign_in(page, env_b)
            time.sleep(5)       # the app writes its session to disk every 3 s while in front
            page.close()
            told = https_setup.notices(tls.h, [(env, "First server, after"), (env_b, "Second server")])
            adb("shell", "cmd", "statusbar", "expand-notifications")
            shot("E21_notices")
            adb("shell", "cmd", "statusbar", "collapse")
            edge("E21", on_b and before and "Second server" in told and "First server, after" not in told,
                 f"old server notified before={before}; signed in to the new one={on_b}; "
                 f"then {[t for t in told if 'server' in t]}; {seen}")
            tls.upstream = A_PORT

        # ---------------------------------------------- S6: handed address, newer UI, keyboard
        def seg_links():
            tls.trust()
            signed_in().close()
            link = f"troubadour://connect?server={quote(https_setup.ADDRESS, safe='')}"
            adb("shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", link)
            time.sleep(4)
            handed = wait(lambda: on_setup() and text_of("address") == https_setup.ADDRESS, 15)
            shot("E22_handed_address")
            edge("E22", bool(handed),
                 "the link opened setup with the address filled in (sent with am start; "
                 "the tap in the phone browser is E26)")
            ok, seen, page = tls.connect("E23")
            edge("E23", ok, seen)
            page.close()
            probe = REPO / "web" / "zz-emulator-probe.txt"
            probe.write_text("probe")
            try:
                mark = len(server_log(env))
                restart_app()
                page = cdp()
                served = wait(lambda: re.search(r'"GET /shell\.js HTTP/\S+" 200\b', server_log(env)[mark:]), 60)
                def rendered():
                    return page.visible_document(https_setup.ADDRESS, ".composer__ta")  # signed in: a sign-in page is a fault
                doc = wait(rendered) if served else None
                shot("E24_server_ui")
                stable = bool(doc and rendered() == doc)
                page.close()
                edge("E24", stable, f"shell.js 200={bool(served)} visible same document={stable}")
            finally:
                probe.unlink()
            adb("shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", "troubadour://setup")
            time.sleep(3)
            adb("shell", "input", "keyevent", "KEYCODE_TAB")
            conn = node("connect")
            tab_to_connect = conn is not None and conn.get("focused") == "true"
            with tls.held():
                adb("shell", "input", "keyevent", "KEYCODE_ENTER")
                started = wait(lambda: "Checking" in text_of("connect"), 15)
                shot("E25_keyboard")
            edge("E25", meta.get("first_ok") and meta.get("focused_first") and tab_to_connect
                 and bool(started) and meta.get("sizes_ok") and meta.get("named_ok"),
                 f"field focused first={meta.get('focused_first')}, Tab reaches Connect="
                 f"{tab_to_connect}, Enter activates={bool(started)}, targets>=48dp="
                 f"{meta.get('sizes_ok')}, every control named={meta.get('named_ok')} "
                 f"{meta.get('unnamed') or ''} (TalkBack is installed in the image but its "
                 "spoken output cannot be read headless: not verified)")


        # ---------------------------------------------- S6b: an external link in chat (E27, gh #47)
        def seg_external():
            """A reply links to another site whose path looks like a workspace file,
            while the account's sandbox really holds that file. Tapping the link
            must hand it to the system browser: the WebView stays on the chat and
            opens no file preview or card (MainActivity.shouldOverrideUrlLoading)."""
            ext = "https://example.com/workspace/index.html"
            ws = Path(env.tmp) / "sand" / str(uid) / "config" / "workspace"
            ws.mkdir(parents=True, exist_ok=True)
            (ws / "index.html").write_text("<!doctype html><h1>local twin</h1>")
            env.store.events_append(env.chat, "assistant_message", {
                "text": f"The demo lives at {ext} and the docs at "
                        f"[the guide]({ext}?ref=workspace/notes.md)."})
            browsers = adb("shell", "cmd", "package", "query-activities", "--brief",
                           "-a", "android.intent.action.VIEW",
                           "-c", "android.intent.category.BROWSABLE", "-d", ext)
            page = signed_in()
            sel = f'.bubble--agent a[href="{ext}"]'
            if not has(page, sel, 45000):
                page.evaluate("nav('chat')")
            if not has(page, sel, 30000):
                edge("E27", False, "the reply with the external link never appeared")
                return
            time.sleep(2)              # let file-card hydration finish before looking
            before = page.evaluate("location.href")
            cards_before = page.count(".bubble--agent .file-card")
            # the link's centre in page pixels, mapped onto the WebView's screen bounds
            r = page.evaluate(
                "(() => { const a = [...document.querySelectorAll('.bubble--agent a')]"
                f".find(n => n.getAttribute('href') === {json.dumps(ext)});"
                " a.scrollIntoView({block: 'center'}); const b = a.getBoundingClientRect();"
                " return {x: b.left + b.width / 2, y: b.top + b.height / 2,"
                " w: innerWidth, h: innerHeight}; })()")
            time.sleep(1)
            wv = next((n for n in ui().iter("node")
                       if n.get("class") == "android.webkit.WebView"
                       and n.get("package") == PKG), None)
            if wv is None:
                edge("E27", False, "no WebView on screen to tap")
                return
            x1, y1, x2, y2 = map(int, re.findall(r"\d+", wv.get("bounds")))
            tx = x1 + round(r["x"] * (x2 - x1) / r["w"])
            ty = y1 + round(r["y"] * (y2 - y1) / r["h"])
            adb("logcat", "-c")
            adb("shell", "input", "tap", str(tx), str(ty))

            front = wait(lambda: (lambda t: t if t and not t.startswith(PKG) else "")(resumed()), 15)
            shot("E27_external_link")
            starts = [ln for ln in adb("logcat", "-d", "-s", "ActivityTaskManager:I").splitlines()
                      if "START" in ln and "android.intent.action.VIEW" in ln]
            intent_ok = any(re.search(r"\bdat=https://example\.com/", ln) for ln in starts)
            after = page.evaluate("location.href")
            view = page.evaluate("typeof state === 'object' ? state.view : ''")
            preview = page.count(".fprev-ov")
            cards = page.count(".bubble--agent .file-card")
            edge("E27", intent_ok and bool(front) and after == before and view == "chat"
                 and preview == 0 and cards == cards_before == 0,
                 f"VIEW intent={intent_ok} front={front or resumed()!r} webview stayed="
                 f"{after == before} view={view!r} preview={preview} file cards={cards} "
                 f"browsers={browsers.splitlines()[-1:] or 'none'}")
            page.close()

        # ---------------------------------------------- S7: the phone browser's own tap (E26)
        def seg_browser():
            """The real route a person takes: the server's page in the phone's browser
            offers the app; after downloading it the app can be opened with this
            server's address filled in. (#43 moved both affordances: the offer is
            the navbar phone glyph, and the hand-off lives in Settings.)"""
            pkgs = adb("shell", "pm", "list", "packages")
            chrome = "com.android.chrome"
            if chrome not in pkgs:
                not_run("E26", "no browser in the emulator image")
                return
            reset_app()                      # the app is installed, with no address yet
            adb("shell", "am", "force-stop", chrome)
            adb("shell", "pm", "clear", chrome)
            # Right after boot the first start can leave the app's setup screen in
            # front (measured on CI when this segment ran first): start Chrome
            # again until it is the activity in front, and keep what am said.
            starts = []
            for _ in range(4):
                starts.append(adb("shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
                                  "-d", f"{A}/", "-n", f"{chrome}/com.google.android.apps.chrome.Main"))
                if wait(lambda: resumed().startswith(chrome), 20):
                    break
            (SHOTS / "E26_chrome_start.txt").write_text(
                "\n---\n".join(starts) + f"\nin front: {resumed()}\n")

            def screen_texts(bounds=False):
                out = []
                for n in ui().iter("node"):
                    for k in ("text", "content-desc"):
                        if n.get(k):
                            out.append(f"{n.get(k)}  {n.get('bounds')} {n.get('class')}"
                                       if bounds else n.get(k))
                return out

            def web_area(root):
                """The part of the screen the page itself occupies: Chrome's
                WebView node, or else everything below its toolbar."""
                page_node = next((n for n in root.iter("node")
                                  if n.get("class") == "android.webkit.WebView"
                                  and n.get("package") == chrome), None)
                if page_node is not None:
                    return tuple(map(int, re.findall(r"\d+", page_node.get("bounds"))))
                menu = next((n for n in root.iter("node")
                             if n.get("content-desc") == "More options"), None)
                top = int(re.findall(r"\d+", menu.get("bounds"))[3]) if menu is not None else 280
                return (0, top, 1080, 2340)

            def inside(n, area):
                cx, cy = center(n)
                return area[0] < cx < area[2] and area[1] < cy < area[3]

            taps = []                            # where each tap went, for the step log

            def tap_text(*needles, exact=False, web=False):
                """Tap the first node labelled with one of the needles. web=True:
                only inside the page Chrome draws (its WebView node), wherever the
                page puts it; the navbar sits just under the address bar, which
                the fixed window below would miss (measured on CI: centre y=375)."""
                root = ui()
                area = web_area(root) if web else (0, 420, 1080, 2300)   # native: below the toolbar
                for n in root.iter("node"):
                    label = (n.get("text") or n.get("content-desc") or "").strip()
                    if label and any((label.lower() == x.lower()) if exact else (x.lower() in label.lower())
                                     for x in needles):
                        point = tap_point(n, area, root if web else None)
                        if point is None:
                            continue
                        adb("shell", "input", "tap", str(point[0]), str(point[1]))
                        taps.append(f"{label!r} at {point}, listed {n.get('bounds')}")
                        return label
                return None

            def page_fields():
                """Where to tap for the page's Email and Password fields, top to
                bottom: the fields themselves when Chrome lists them, else their
                <label>s, which focus their field when tapped (an empty field has
                no text, and the CI dump listed only the labels, as Views)."""
                root = ui()
                area = web_area(root)
                fields = [n for n in root.iter("node")
                          if n.get("class") == "android.widget.EditText"
                          and n.get("package") == chrome and inside(n, area)]
                if len(fields) < 2:
                    fields = [n for n in root.iter("node")
                              if (n.get("text") or n.get("content-desc") or "").strip()
                              in ("Email", "Password") and inside(n, area)]
                return sorted(fields, key=lambda n: center(n)[1])[:2]

            glyph = "Get the Android app"       # the navbar indicator's name in a phone browser

            def chrome_chores():
                """Chrome's own first-run and save-password screens, whichever of
                them this build shows. Never a bare "Never": it would also match the
                page's own "Never show again"."""
                t = tap_text("Accept & continue", "Use without an account", "No thanks",
                             "No, thanks", "Not now", "Got it", "Skip") \
                    or tap_text("Never", exact=True)
                # "Save password?" is a banner over the navbar with no Not now
                # (CI: it covered the app glyph); a person swipes it away.
                ban = next((n for n in ui().iter("node")
                            if n.get("text") == "Save password?"), None)
                if ban is not None:
                    x, y = center(ban)
                    adb("shell", "input", "swipe", str(x), str(y), str(x), "20", "250")
                    t = t or "swiped away Save password?"
                return t

            # Up to the server's sign-in page, through Chrome's first-run screens.
            for _ in range(10):
                if len(page_fields()) >= 2 or any(glyph in t for t in screen_texts()):
                    break
                chrome_chores()
                time.sleep(3)
            shot("E26_browser_loaded")
            # Sign in as a person does: #43 put the offer in the signed-in navbar.
            steps = []
            fields = page_fields()
            steps.append(f"sign-in fields on the page: {len(fields)}")
            if len(fields) >= 2:
                adb("shell", "input", "tap", *map(str, center(fields[0])))
                time.sleep(1)
                adb("shell", "input", "text", env.email)
                time.sleep(1)
                # The keyboard moves the form, so a tap at a position read
                # before it opened lands on the email field (measured on CI).
                # Move on with Tab, and check where the focus landed.
                adb("shell", "input", "keyevent", "61")
                time.sleep(1)

                def focused_field():
                    root = ui()
                    area = web_area(root)
                    for n in root.iter("node"):
                        if n.get("class") == "android.widget.EditText" \
                                and n.get("package") == chrome and n.get("focused") == "true" \
                                and inside(n, area):
                            return n
                    return None

                f = focused_field()
                still_email = f is not None and env.email in (f.get("text") or "")
                steps.append("after Tab the focus is on "
                             + ("the email field" if still_email else
                                "another field" if f is not None else "no listed field"))
                if still_email:
                    again = page_fields()
                    if len(again) >= 2:
                        adb("shell", "input", "tap", *map(str, center(again[1])))
                        time.sleep(1)
                        f = focused_field()
                        steps.append("tapped the password label; focus now on "
                                     + ("the email field" if f is not None and env.email
                                        in (f.get("text") or "") else "another field"))
                adb("shell", "input", "text", env.password)
                time.sleep(1)
                adb("shell", "input", "keyevent", "66")
            for _ in range(15):
                if any(glyph in t for t in screen_texts()):
                    break
                chrome_chores()                  # "Save password?" comes up here
                time.sleep(3)
            signed_in_chrome = any(glyph in t for t in screen_texts())
            steps.append(f"signed in, navbar offers the app: {signed_in_chrome}")
            (SHOTS / "E26_screen_texts.txt").write_text("\n".join(screen_texts(bounds=True)))
            shot("E26_signed_in")
            # Tapping the navbar glyph opens the modal; its Download gets the APK.
            def tap_glyph():
                """The navbar button itself, not the screen-reader announcement
                of it (an off-screen live region with the same words)."""
                root = ui()
                area = web_area(root)
                nodes = list(root.iter("node"))
                for n in nodes:
                    label = (n.get("text") or n.get("content-desc") or "").strip()
                    if glyph in label and n.get("class") == "android.widget.Button":
                        seen.append(f"{n.get('bounds')} inside={inside(n, area)}")
                        if inside(n, area):
                            adb("shell", "input", "tap", *map(str, center(n)))
                            return label
                seen.append(f"no glyph button among {len(nodes)} nodes")
                return None

            def modal_controls():
                return [t for t in screen_texts(bounds=True)
                        if any(w in t for w in ("Download", "Dismiss", "Never show"))]

            # Chrome's sheets ("Save password?") swallow the first tap after
            # sign-in (CI: glyph tapped, no modal). Clear them and tap again.
            got, modal, seen = None, [], []
            for attempt in range(4):
                steps.append(f"round {attempt + 1}: chores={chrome_chores()!r} keyboard closed={hide_keyboard(adb)}")
                time.sleep(1)
                got = wait(tap_glyph, 30 if attempt == 0 else 10)
                if not got:
                    continue
                if wait(lambda: modal_controls(), 6):
                    modal = modal_controls()
                    break
            steps.append(f"navbar glyph tapped: {got!r} (round {attempt + 1}); saw {seen[-3:]}")
            steps.append(f"modal controls on screen: {modal}")
            if got and modal:
                got = tap_text("Download", exact=True, web=True) and got
            else:
                got = None
            steps.append(f"tapped the offer and Download: {bool(got)}")
            link = None
            opened_settings = False

            def install_prompt():
                return any("install unknown apps" in t for t in screen_texts())

            for _ in range(15):
                time.sleep(2)
                if install_prompt():
                    # Chrome opened the downloaded APK and Android asks to allow
                    # installs from Chrome. The app is installed already here, as
                    # it is for someone back from installing it: return to Chrome.
                    steps.append(f"install prompt: {tap_text('Cancel', exact=True)}")
                    continue
                # Chrome may ask about the download itself
                t = tap_text("Download anyway", "Download", "Continue", "OK", "Allow", exact=True)
                if t:
                    steps.append(f"tapped {t!r} in {resumed()}")
                    # when the download finishes Chrome opens the APK (measured on
                    # CI): let that prompt come and go before 'Open the app'
                    if wait(install_prompt, 30):
                        steps.append(f"install prompt: {tap_text('Cancel', exact=True)}")
                    continue
                if not resumed().startswith(chrome):      # a tap there would land elsewhere
                    steps.append(f"waiting, in front: {resumed()}")
                    continue
                # #43 moved the "Open the app" hand-off to Settings -> Android app.
                link = tap_text("Open the app", exact=True, web=True)
                if not link:
                    if not opened_settings:                  # deep link to that group
                        adb("shell", "am", "start", "-a", "android.intent.action.VIEW",
                            "-d", f"{A}/#settings/android-app", "-n",
                            f"{chrome}/com.google.android.apps.chrome.Main")
                        opened_settings = True
                        time.sleep(4)
                    link = wait(lambda: tap_text("Open the app", exact=True, web=True), 20)
                    if not link and tap_text("Android app", exact=True, web=True):   # the section rail
                        time.sleep(2)
                        link = tap_text("Open the app", exact=True, web=True)
                    for down in ([True] * 15 + [False] * 15) if opened_settings is True else []:
                        if link:
                            break
                        ys = ("1700", "800") if down else ("800", "1700")
                        adb("shell", "input", "swipe", "540", ys[0], "540", ys[1], "300")
                        time.sleep(1)
                        link = tap_text("Open the app", exact=True, web=True)
                    shown = [t for t in screen_texts(bounds=True) if "[0,0][0,0]" not in t or "Open the app" in t]
                    steps += [f"settings: {len(shown)} on screen, e.g. {shown[:3]}, link {[t for t in shown if 'Open the' in t]}"] if opened_settings is True else []
                    opened_settings = 2                      # scrolled once; not on every pass
                    if link:
                        steps.append("hand-off taken from Settings -> Android app")
                if link:
                    steps.append(f"tapped in Chrome: {taps[-1]}")
                    time.sleep(3)
                    steps.append(f"then in front: {resumed()}")
                    if install_prompt():                   # it came late, over the hand-off
                        steps.append(f"install prompt: {tap_text('Cancel', exact=True)}")
                        link = None
                        continue
                    break
            print("E26 steps: " + " | ".join(steps), flush=True)   # whole, unlike the edge detail
            (SHOTS / "E26_offer_texts.txt").write_text(
                "\n".join(steps) + "\n---\n" + "\n".join(screen_texts(bounds=True)))
            signed = bool(got)
            time.sleep(5)
            shot("E26_after_tap")
            handed = wait(lambda: on_setup() and text_of("address") == A, 20)
            edge("E26", bool(signed) and bool(link) and bool(handed),
                 f"offered the app on the server's page={bool(signed)}, tapped 'Open the app' in Chrome={bool(link)}, "
                 f"the app opened on setup with {text_of('address') or 'no address'}"
                 f" [{'; '.join(steps[:4])}]")

        only = {x for x in os.environ.get("J13_ONLY", "").split(",") if x}
        for name, edges, fn in (
                ("setup", ["E03", "E04", "E05", "E06", "E08"], seg_setup),
                ("connect", ["E01", "E02", "E07", "E13", "E14", "E09"], seg_connect),
                ("offline", ["E10", "E11", "E12"], seg_offline),
                ("notify", ["E16", "E17", "E28", "E29", "E15"], seg_notify),
                ("updates", ["E18", "E19", "E20", "E21"], seg_updates),
                ("links", ["E22", "E23", "E24", "E25"], seg_links),
                ("prose", ["E30"], partial(round_prose.walk, signed_in, edge, shot)),
                ("external", ["E27"], seg_external),
                ("browser", ["E26"], seg_browser)):
            if only and name not in only:
                continue
            print(f"-- segment {name}", flush=True)
            try:
                fn()
            except Exception as exc:  # noqa: BLE001 - one segment must not cost the rest
                import traceback
                traceback.print_exc()
                # what the device itself says about why (app crash, kill, ANR)
                log = adb("logcat", "-d", "-t", "400")
                (SHOTS / f"abort_{name}.logcat.txt").write_text("\n".join(
                    ln for ln in log.splitlines() if re.search(
                        r"FATAL|AndroidRuntime|org\.troubadour|TBNotify|TBCache|chromium|"
                        r"lowmemory|ActivityManager.*(troubadour|kill)", ln, re.I))[-60000:])
                shot(f"abort_{name}")
                for eid in edges:
                    if VERDICT[f"J13-{eid}"][0] == "not-run":
                        VERDICT[f"J13-{eid}"] = ("not-run", f"segment {name} aborted: {exc!r}"[:200])
                (APKDIR / "build.json").write_text(json.dumps(rec))
                adb("shell", "input", "keyevent", "3")
    finally:
        if "tls" in locals():
            tls.close()
        env.stop()
        env_b.stop()
        other.shutdown()
        if os.environ.get("J13_KEEP") != "1":
            subprocess.run(["docker", "rm", "-f", EMU], capture_output=True)

    rows = [(eid, v, d) for eid, (v, d) in sorted(VERDICT.items())]
    counts = {k: sum(1 for _, v, _ in rows if v == k) for k in ("pass", "fail", "not-run")}
    print(f"\nflow J13 (personas P1-P4) | edges {len(rows) - counts['not-run']}/{len(rows)} "
          f"exercised | criterion: edge, not edge-pair")
    print(f"verdicts: {counts['pass']} pass, {counts['fail']} fail, {counts['not-run']} not-run")
    for eid, v, d in rows:
        if v != "pass":
            print(f"  {v}: {eid} {d}")
    (SHOTS / "verdicts.json").write_text(json.dumps(VERDICT, indent=1))
    return 1 if counts["fail"] or counts["not-run"] else 0


if __name__ == "__main__":
    sys.exit(main())
