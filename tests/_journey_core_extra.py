"""Executable checks for onboarding, replay and chat journey edges (#71).

Called from @edge registrations in tests/test_journeys_core.py.  Each check
builds its own private account/server/state and returns ``(ok, detail)``;
nothing here mutates a running instance or depends on the shared suite env.
"""
from __future__ import annotations

import base64
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
from PIL import Image
from playwright.sync_api import expect

from journey_kit import Env, free_port, install_journey_docker_stub

ROOT = Path(__file__).resolve().parents[1]


def _page(ctx, env):
    """A private page bound to ``env`` at this edge's viewport."""
    c = ctx.browser.new_context(
        viewport=ctx.size, service_workers="block",
        has_touch=(ctx.vp == "m"), color_scheme="light",
        reduced_motion="reduce")
    ctx._ctxs.append(c)
    c.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
    pg = c.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.goto(env.base, wait_until="domcontentloaded")
    return pg


@contextmanager
def _local_provider(handler):
    http = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{http.server_port}/v1"
    finally:
        http.shutdown()
        http.server_close()


# --------------------------------------------------------------- J01-E16
class _SetupProvider(BaseHTTPRequestHandler):
    """Loopback OpenAI-compatible endpoint with the setup flows' answers."""

    def log_message(self, *args):
        pass

    def _send(self, body, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        self._send({"data": [{"id": "demo", "context_length": 8192}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body["model"] == "denied":
            return self._send({"error": "private provider detail"}, 401)
        if body["model"] != "demo":
            return self._send({"choices": [{"message": {"content": "no call"}}]})
        if not any(tool["function"]["name"] == "setup_check"
                   for tool in body.get("tools", [])):
            return self._send({"choices": [{"message": {"content": "Welcome!"}}]})
        assert set(body) == {"model", "messages", "stream", "tools"}
        assert body["tools"][0]["function"]["name"] == "setup_check"
        call = {"id": "probe", "type": "function",
                "function": {"name": "setup_check", "arguments": "{}"}}
        self._send({"choices": [{"message": {"tool_calls": [call]}}]})


def onboarding(ctx):
    """J01-E16: owner claim, failed checks retried, reload resume, chat opens."""
    checks = []

    def check(name, ok):
        checks.append((name, bool(ok)))

    with tempfile.TemporaryDirectory(prefix="tb71-",
                                      dir=os.environ.get("TMPDIR")) as tmp:
        tmp = Path(tmp)
        with _local_provider(_SetupProvider) as address:
            env = dict(
                os.environ, TROUBADOUR_PORT=str(free_port()),
                TROUBADOUR_BIND="127.0.0.1", TROUBADOUR_DB_PATH=str(tmp / "d.db"),
                TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
                TROUBADOUR_SANDBOX_MODE="elastic",
                TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS="127.0.0.1",
                TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS="none",
                TROUBADOUR_ENV_FILE="", TROUBADOUR_CRON_ENABLED="false",
                TROUBADOUR_NIGHTLY_ENABLED="false",
                TROUBADOUR_HEARTBEAT_ENABLED="false")
            code = subprocess.check_output(
                [sys.executable, "-m", "server.setup_owner",
                 "--valid-seconds", "600"], env=env, cwd=ROOT,
                text=True).splitlines()[-1]
            port = int(env["TROUBADOUR_PORT"])
            base = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [sys.executable, "-m", "server.main"], env=env, cwd=ROOT,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            pg = None
            try:
                for _ in range(120):
                    time.sleep(0.25)
                    try:
                        if requests.get(base + "/", timeout=1).ok:
                            break
                    except requests.RequestException:
                        pass
                c = ctx.browser.new_context(
                    viewport=ctx.size, service_workers="block",
                    reduced_motion="reduce")
                ctx._ctxs.append(c)
                pg = c.new_page()
                pg.add_init_script("localStorage.setItem('tb-theme', 'light')")

                def shot(step, labels=True):
                    check("no overflow " + step,
                          pg.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    if labels:
                        check("labels " + step,
                              pg.evaluate("Array.from(document.querySelectorAll('input'))"
                                          ".every(i => i.labels.length)"))
                    ctx.shot(pg, step)

                pg.goto(base)
                pg.wait_for_selector("#setup-code")
                shot("claim")
                pg.keyboard.press("Tab")
                check("keyboard order",
                      pg.evaluate("document.activeElement.id") == "setup-email")
                check("signup closed when owner setup is pending",
                      requests.post(base + "/api/register", json={},
                                    timeout=10).status_code == 403)
                pg.fill("#setup-code", "wrong")
                pg.fill("#setup-email", "owner@example.invalid")
                pg.fill("#setup-password", secrets.token_urlsafe())
                pg.click("form .btn--primary")
                pg.get_by_text("check your setup code", exact=False).wait_for()
                check("wrong code refused",
                      pg.locator("#setup-email").is_visible()
                      and pg.locator("#setup-base_url").count() == 0)
                pg.fill("#setup-code", code)
                pg.click("form .btn--primary")
                pg.wait_for_selector("#setup-base_url")
                check("code not in URL", code not in pg.url)
                pg.reload()
                pg.wait_for_selector("#setup-base_url")
                check("reload resumes the model step",
                      pg.locator("#setup-base_url").is_visible())
                shot("model")

                # Failed checks can be retried at the model step.
                pg.fill("#setup-base_url", "http://192.168.1.12/v1")
                pg.fill("#setup-model", "demo")
                pg.click("form .btn--primary")
                pg.get_by_text("private or local", exact=False).wait_for()
                check("private endpoint refused",
                      pg.get_by_text("private or local", exact=False).count() >= 1)
                pg.fill("#setup-base_url", address)
                pg.fill("#setup-model", "demo")
                pg.context.set_offline(True)
                pg.click("form .btn--primary")
                pg.get_by_text("check your connection", exact=False).wait_for()
                pg.context.set_offline(False)
                pg.fill("#setup-model", "denied")
                pg.click("form .btn--primary")
                pg.get_by_text("refused access", exact=False).wait_for()
                check("provider error kept private",
                      "private provider detail" not in pg.content())
                pg.fill("#setup-model", "plain")
                pg.click("form .btn--primary")
                pg.get_by_text("no valid tool call", exact=False).wait_for()
                pg.get_by_text("Find available models").click()
                expect(pg.locator("#setup-model")).to_have_value("demo")
                pg.click("form .btn--primary")
                pg.wait_for_selector("#setup-agent_name")
                shot("profile")
                pg.reload()
                pg.wait_for_selector("#setup-agent_name")
                check("reload resumes the profile step",
                      pg.locator("#setup-agent_name").is_visible())

                if ctx.vp == "m":
                    pg.get_by_text("Skip personalization").click()
                else:
                    pg.fill("#setup-agent_name", "Juniper")
                    pg.fill("#setup-identity", "I help with notes.")
                    pg.fill("#setup-preferences", "Short answers.")
                    pg.click("form .btn--primary")
                pg.wait_for_selector(".sidebar", state="attached")
                pg.wait_for_selector(".composer__ta", timeout=10000)
                shot("ready", labels=False)
                me = pg.request.get(base + "/api/me").json()
                check("one owner and setup step cleared",
                      me.get("is_owner") is True and not me.get("setup_step"))
                if ctx.vp != "m":
                    check("agent name saved", me.get("agent_name") == "Juniper")
                    for file, value in (("USER", "Short answers."),
                                        ("IDENTITY", "I help with notes.")):
                        saved = pg.request.get(base + "/api/memory/" + file).json()["text"]
                        check(file + " saved once", saved.count(value) == 1)
                check("chat opens after setup",
                      pg.locator(".sidebar").is_visible()
                      and pg.locator(".composer__ta").is_visible())
                check("setup closed",
                      pg.request.post(base + "/api/setup/model", data={}).status == 403)
            finally:
                if pg is not None:
                    pg.close()
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
    failed = [n for n, ok in checks if not ok]
    return not failed, (f"{len(checks)} checks" if not failed
                        else "failed: " + ", ".join(failed[:6]))


# --------------------------------------------------------------- J02-E10
def restart_mid_turn(ctx):
    """J02-E10: a server restart mid-turn leaves one interrupted row, Stop clears."""
    steps = [{"role": "assistant", "content": "slow streaming reply " * 60}]
    env = Env(steps=steps, stream_delay=0.1, chunk=4).start()
    try:
        pg = _page(ctx, env)
        pg.wait_for_selector(".sidebar", state="attached")
        pg.fill(".composer__ta", "tell me the long story")
        pg.press(".composer__ta", "Enter")
        pg.wait_for_selector(".composer__stop", timeout=10000)
        live_control = pg.locator(".composer__stop").count() == 1
        time.sleep(0.5)
        env.outage()
        time.sleep(1.2)
        still_stop = pg.locator(".composer__stop").count() == 1
        env.recover()
        pg.wait_for_function(
            "() => !document.querySelector('.composer__stop')", timeout=30000)
        cleared = pg.locator(".composer__stop").count() == 0
        s = env.session()
        chats = s.get(env.base + "/api/chats", timeout=10).json()
        rows = chats if isinstance(chats, list) else chats.get("chats", [])
        interrupted = []
        for c in rows:
            ev = s.get(f"{env.base}/api/chats/{c['id']}/events?after=0",
                       timeout=10).json()
            interrupted += [e for e in ev if e.get("type") == "interrupted"]
        api_one = len(interrupted) == 1
        pg.reload(wait_until="domcontentloaded")
        pg.wait_for_selector(".sidebar", state="attached")
        pg.get_by_text("ended before it finished", exact=False).first.wait_for(
            timeout=15000)
        shown = pg.get_by_text("ended before it finished", exact=False).count()
        pg.reload(wait_until="domcontentloaded")
        pg.wait_for_selector(".sidebar", state="attached")
        pg.get_by_text("ended before it finished", exact=False).first.wait_for(
            timeout=15000)
        again = pg.get_by_text("ended before it finished", exact=False).count()
        ctx.shot(pg, "recovered")
        ok = (live_control and still_stop and cleared and api_one
              and shown == 1 and again == 1 and not pg.errors)
        return ok, (f"live={live_control} stop_after_kill={still_stop} "
                    f"cleared={cleared} api_rows={len(interrupted)} "
                    f"shown={shown} after_reload={again} errors={pg.errors[:2]}")
    finally:
        env.stop()


# --------------------------------------------------------------- J03-E07
LONG_OUTPUT = "".join(f"row {i} — sample data\n" for i in range(150))
SHORT_OUTPUT = "done\n"


def tool_expand(ctx):
    """J03-E07: expand a >600-char tool result; scroll inside; copy is full."""
    def seed(store, uid, chat):
        store.events_append(chat, "user_message", {"text": "Check output"})
        store.events_append(chat, "tool_result",
                            {"ok": True, "output": LONG_OUTPUT})
        store.events_append(chat, "tool_result",
                            {"ok": True, "output": SHORT_OUTPUT})
        store.events_append(chat, "assistant_message", {"text": "Finished"})

    env = Env(seed=seed).start()
    try:
        pg = _page(ctx, env)
        pg.wait_for_selector(".sidebar", state="attached")
        pg.locator(".actgroup > summary").first.press("Enter")
        pg.locator(".tool:has(.tool__more)").first.wait_for(timeout=10000)
        cards = pg.locator(".tool")
        card = pg.locator(".tool:has(.tool__more)").first
        more = card.locator(".tool__more summary")
        more.press("Enter")
        pre = card.locator(".tool__more pre")
        expect(pre).to_be_visible(timeout=8000)
        full = pre.text_content() == LONG_OUTPUT
        scrolled = pre.evaluate(
            "e => { e.scrollTop = e.scrollHeight; return e.scrollTop > 0"
            " && e.scrollHeight > e.clientHeight"
            " && getComputedStyle(e).overflowY === 'auto'; }")
        short_card = pg.locator(".tool:not(:has(.tool__more))").first
        negative = (pg.locator(".tool__more").count() == 1
                    and cards.count() == 2
                    and SHORT_OUTPUT.strip() in (short_card.text_content() or ""))
        pg.context.grant_permissions(["clipboard-read", "clipboard-write"],
                                     origin=env.base)
        pg.evaluate("navigator.clipboard.writeText('empty')")
        card.locator(".copybtn").click()
        copied = pg.evaluate("navigator.clipboard.readText()")
        copied_ok = copied == LONG_OUTPUT
        ctx.shot(pg, "expanded")
        ok = full and scrolled and negative and copied_ok and not pg.errors
        return ok, (f"chars={len(copied)} full={full} scroll={scrolled} "
                    f"negative={negative} copied={copied_ok} errors={pg.errors[:2]}")
    finally:
        env.stop()


# --------------------------------------------------------------- J03-E26
def progress_copy(ctx):
    """J03-E26: stream prose between tools, refresh mid-turn, keyboard expand, copy."""
    def seed(store, uid, chat):
        store.claim_greeting(uid)
        store.settings_put(uid, {"context_window": 32768})

    call = {"name": "chat.list", "arguments": "{}" + " " * 6,
            "fragment_arguments": True}
    steps = [{"content": "**First**", "tool_calls": [call]},
             {"content": "Second", "tool_calls": [call]},
             {"content": "Complete."}]
    env = Env(seed=seed, steps=steps, stream_delay=0.12, chunk=1).start()
    try:
        pg = _page(ctx, env)
        pg.wait_for_selector(".composer__ta")
        pg.fill(".composer__ta", "Inspect")
        pg.press(".composer__ta", "Enter")
        pg.locator(".bubble--progress").first.wait_for(timeout=10000)
        pg.reload(wait_until="domcontentloaded")
        pg.locator(".bubble--agent:not(.bubble--stream) .b__meta .copybtn").last.wait_for(
            timeout=20000)
        rows = pg.locator(".chat__inner > .bubble--agent, .chat__inner > .actgroup").evaluate_all(
            """rows => rows.map(n => n.matches('details') ? 'tools'"""
            """ : n.querySelector('.b__body').innerText)""")
        ordered = rows == ["First", "tools", "Second", "tools", "Complete."]
        collapsed = pg.locator(".actgroup[open]").count() == 0
        no_vision = pg.locator('[data-metric="vision"]').count() == 0
        pg.context.grant_permissions(["clipboard-read", "clipboard-write"],
                                     origin=env.base)
        pg.evaluate("navigator.clipboard.writeText('empty')")
        pg.locator(".bubble--agent .b__meta .copybtn").last.click()
        copied = pg.evaluate("navigator.clipboard.readText()")
        copy_ok = copied == "**First**\n\nSecond\n\nComplete."
        pg.locator(".actgroup > summary").first.focus()
        pg.keyboard.press("Enter")
        expanded = pg.locator(".actgroup[open]").count() == 1
        ctx.shot(pg, "history")
        ok = ordered and collapsed and no_vision and copy_ok and expanded and not pg.errors
        return ok, (f"rows={rows} collapsed={collapsed} copy={copy_ok!r} "
                    f"expanded={expanded} errors={pg.errors[:2]}")
    finally:
        env.stop()


# --------------------------------------------------------------- J03-E27
_FRAME_PNG_BUF = io.BytesIO()
Image.new("RGB", (1600, 900), (12, 40, 90)).save(_FRAME_PNG_BUF, format="PNG")
FRAME_PNG = _FRAME_PNG_BUF.getvalue()


def _frame_env(miss_marker: Path, frame_png: Path) -> str:
    return f"""#!/usr/bin/env bash
if [[ "$1" == inspect ]]; then echo running; exit 0; fi
if [[ "$1" == port ]]; then echo "6080/tcp -> 127.0.0.1:1"; exit 0; fi
if [[ "$1" == exec ]]; then
  cmd="${{@: -1}}"
  case "$cmd" in
    *"base64 -w0 "*)
      f="${{cmd##*base64 -w0 }}"
      case "$f" in
        /home/guest/workspace/screenshots/*)
          if [ -f "{miss_marker}" ]; then echo "base64: read failed" >&2; exit 1; fi ;;
      esac
      base64 -w0 "{frame_png}"; exit $? ;;
    *) cat >/dev/null; echo ok; exit 0 ;;
  esac
fi
exit 0
"""


def frame_pixels(ctx):
    """J03-E27: screenshot action survives replay; unreadable capture explained."""
    steps = [
        {"content": None, "tool_calls": [
            {"id": "call-shot", "name": "desktop.screenshot", "arguments": "{}"}]},
        {"content": "The screen shows a blue window."},
        {"content": "Nothing to capture here."},
        {"content": None, "tool_calls": [
            {"id": "call-miss", "name": "desktop.screenshot", "arguments": "{}"}]},
        {"content": "The capture did not come back."},
    ]
    def seed(store, uid, chat):
        store.claim_greeting(uid)
        store.settings_put(uid, {"context_window": 32768})

    env = Env(seed=seed, steps=steps).start()
    try:
        fix = env.tmp / "frame.png"
        fix.write_bytes(FRAME_PNG)
        miss = env.tmp / "frame-missing"
        stub = env.tmp / "bin" / "docker"
        stub.write_text(_frame_env(miss, fix))
        stub.chmod(0o755)
        pg = _page(ctx, env)
        pg.wait_for_selector(".sidebar", state="attached")

        def counts():
            return pg.locator('.chat__inner [data-metric="vision"]').all_text_contents()

        def bubbles():
            return pg.evaluate("""() => [...document.querySelectorAll(
                '.chat__inner .bubble')].map(n => n.innerText)""")

        def frame_rows():
            return [t for t in bubbles() if "desktop frame attached to this request" in t]

        pg.fill(".composer__ta", "look at the screen")
        pg.press(".composer__ta", "Enter")
        pg.get_by_text("The screen shows a blue window.", exact=False).wait_for(
            timeout=30000)
        pg.wait_for_function(
            "() => document.querySelectorAll('[data-metric=vision]').length === 1"
            " && document.querySelector('[data-metric=vision]').textContent === '1'",
            timeout=15000)
        one_action = counts() == ["1"]
        no_notice = frame_rows() == []
        def aria_label_ok():
            sums = pg.locator('.actgroup__sum:has([data-metric="vision"])')
            return (sums.count() == 1
                    and "1 visual input action" in (sums.first.get_attribute("aria-label") or ""))

        summary = pg.locator('.actgroup__sum:has([data-metric="vision"])').first
        aria = summary.get_attribute("aria-label") or ""
        accessible = "1 visual input action" in aria and aria_label_ok()
        summary.press("Enter")
        detail = pg.locator('.actgroup[open] .bubble--system',
                            has_text="Desktop screenshot")
        keyboard = detail.count() == 1 and detail.is_visible()
        ctx.shot(pg, "capture")

        pg.reload(wait_until="domcontentloaded")
        pg.wait_for_selector(".sidebar", state="attached")
        pg.wait_for_function(
            "() => document.querySelector('[data-metric=vision]')"
            " && document.querySelector('[data-metric=vision]').textContent === '1'",
            timeout=15000)
        pg.locator('.actgroup__sum:has([data-metric="vision"])').first.wait_for(timeout=10000)
        replay_aria = aria_label_ok()
        replay_one = counts() == ["1"] and frame_rows() == [] and replay_aria

        pg.fill(".composer__ta", "and now?")
        pg.press(".composer__ta", "Enter")
        pg.get_by_text("Nothing to capture here.", exact=False).wait_for(timeout=30000)
        pg.wait_for_timeout(600)
        control_quiet = counts() == ["1"] and frame_rows() == [] and aria_label_ok()

        miss.write_text("1")
        pg.fill(".composer__ta", "and again?")
        pg.press(".composer__ta", "Enter")
        pg.get_by_text("The capture did not come back.", exact=False).wait_for(
            timeout=30000)
        pg.get_by_text("could not be read", exact=False).first.wait_for(timeout=15000)
        lost = [t for t in bubbles() if "could not be read" in t]
        no_attach = (counts() == ["1"] and frame_rows() == []
                     and len(lost) == 1 and aria_label_ok())
        overflow = pg.evaluate(
            "() => document.documentElement.scrollWidth - innerWidth")
        layout = overflow <= 1
        if ctx.vp == "m":
            box = pg.evaluate(
                """() => { const b = [...document.querySelectorAll(
                     '.chat__inner .bubble')].find(n => n.innerText.includes(
                     'could not be read'));
                   if (!b) return null;
                   b.scrollIntoView({block: 'center'});
                   const r = b.getBoundingClientRect();
                   const c = document.querySelector('.composer');
                   const cr = c ? c.getBoundingClientRect() : null;
                   return {left: r.left, right: r.right, top: r.top,
                           bottom: r.bottom, composerTop: cr ? cr.top : 9999};
                }""")
            layout = layout and bool(box) and box["left"] >= 0 and box["right"] <= 376 \
                and box["top"] >= 0 and box["bottom"] <= box["composerTop"]
        ctx.shot(pg, "unreadable")
        ok = (one_action and no_notice and accessible and keyboard and replay_one
              and control_quiet and no_attach and layout and not pg.errors)
        return ok, (f"one={one_action} notice={no_notice} aria={accessible} "
                    f"kbd={keyboard} replay={replay_one} replay_aria={replay_aria} "
                    f"control={control_quiet} lost={no_attach} "
                    f"layout={layout} overflow={overflow} errors={pg.errors[:2]}")
    finally:
        env.stop()


# --------------------------------------------------------------- J03-E25
class _PixelProvider(BaseHTTPRequestHandler):
    """Loopback model that lists/reopens chat photos and answers by pixels."""

    seen: list = []

    def log_message(self, *args):
        pass

    def _send(self, body):
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._send({"data": [{"id": "pixel-model", "context_length": 32768}]})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        msgs = body.get("messages") or []
        last_h = -1
        for idx, m in enumerate(msgs):
            if m.get("role") == "user" and isinstance(m.get("content"), str):
                last_h = idx
        after = msgs[last_h + 1:]
        tool_msgs = [m for m in after if m.get("role") == "tool"]
        record = {"human": msgs[last_h]["content"] if last_h >= 0 else None,
                  "tool_results": [m.get("content") for m in tool_msgs],
                  "images": []}
        msg = None
        if not tool_msgs:
            msg = {"content": None, "tool_calls": [{
                "id": "c1", "type": "function",
                "function": {"name": "chat.attachments", "arguments": "{}"}}]}
        results = [m.get("content") if isinstance(m.get("content"), str) else ""
                   for m in tool_msgs]
        shown = any(("re-sent" in r) or ("could not be read" in r) for r in results)
        if msg is None and not shown:
            rows = None
            target = None
            for text in results:
                start = text.find("[")
                if start < 0:
                    continue
                try:
                    parsed = json.loads(text[start:])
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, list) and any(
                        isinstance(r, dict) and "in_window" in r for r in parsed):
                    rows = parsed
            if rows:
                target = next((r for r in rows
                               if str(r.get("mime", "")).startswith("image/")
                               and not r.get("in_window")), None)
                target = target or (rows[0] if rows else None)
            if target:
                msg = {"content": None, "tool_calls": [{
                    "id": "c2", "type": "function",
                    "function": {"name": "chat.show_attachment",
                                 "arguments": json.dumps({"id": target["id"]})}}]}
            else:
                msg = {"content": "No photos are posted in this chat."}
        if msg is None:
            color = None
            for m in after:
                content = m.get("content")
                if not isinstance(content, list):
                    continue
                for part in content:
                    if not isinstance(part, dict) or part.get("type") != "image_url":
                        continue
                    url = (part.get("image_url") or {}).get("url", "")
                    if "," not in url:
                        continue
                    raw = base64.b64decode(url.split(",", 1)[1])
                    try:
                        im = Image.open(io.BytesIO(raw)).convert("RGB")
                        r, g, b = im.getpixel((0, 0))
                    except Exception:  # noqa: BLE001
                        continue
                    color = ("red" if r > 160 and r > g + 40 and r > b + 40
                             else "blue" if b > 160 and b > r + 40 and b > g + 40
                             else "other")
                    record["images"].append({"bytes": len(raw), "rgb": [r, g, b],
                                             "color": color})
            if color == "red":
                msg = {"content": "The earlier picture was red."}
            elif color == "blue":
                msg = {"content": "The picture was blue."}
            else:
                msg = {"content": "I could not read that picture."}
        _PixelProvider.seen.append(record)
        self._send({
            "id": "pixel", "object": "chat.completion",
            "model": body.get("model", "pixel-model"),
            "choices": [{"index": 0, "finish_reason":
                         "tool_calls" if msg.get("tool_calls") else "stop",
                         "message": {"role": "assistant", **msg}}],
            "usage": {}})


def image_replay(ctx):
    """J03-E25: list/reopen an earlier photo without upload; unreadable explained."""
    import sqlite3
    from unittest.mock import patch

    from server import config
    from server.db import Store

    def png(color):
        buf = io.BytesIO()
        Image.new("RGB", (24, 24), color).save(buf, format="PNG")
        return buf.getvalue()

    checks = []

    def check(name, ok):
        checks.append((name, bool(ok)))

    _PixelProvider.seen = []
    with tempfile.TemporaryDirectory(prefix="tb71-img-",
                                      dir=os.environ.get("TMPDIR")) as tmp:
        tmp = Path(tmp)
        db = tmp / "d.db"
        upl = tmp / "upl"
        upl.mkdir()
        with _local_provider(_PixelProvider) as model_url:
            with patch.object(config, "UPLOAD_ROOT", str(upl)):
                store = Store(str(db))
                uid = store.create_user("image-replay@example.test",
                                        "journey-pass-1")
                cid = store.assistant_chat(uid)
                red_png, blue_png = png("red"), png("blue")
                (upl / "red.png").write_bytes(red_png)
                (upl / "blue.png").write_bytes(blue_png)
                red = store.attachment_add(uid, cid, "red.png", "image/png",
                                           len(red_png), "red.png")
                store.events_append(cid, "user_message", {
                    "text": "look at this photo", "attachments": [red]})
                store.events_append(cid, "assistant_message", {
                    "text": "A red photo."})
                blue = store.attachment_add(uid, cid, "blue.png", "image/png",
                                            len(blue_png), "blue.png")
                store.events_append(cid, "user_message", {
                    "text": "and this one?", "attachments": [blue]})
                store.events_append(cid, "assistant_message", {
                    "text": "A blue photo."})
                store.settings_put(uid, {
                    "base_url": model_url, "api_key": "k",
                    "model": "pixel-model", "context_window": 32768})
                cookie = store.new_session(uid)
            port = free_port()
            base = f"http://127.0.0.1:{port}"
            # This journey checks stored photos, not Docker or a live desktop.
            bin_dir = install_journey_docker_stub(tmp)
            env = dict(
                os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
                TROUBADOUR_PORT=str(port),
                TROUBADOUR_BIND="127.0.0.1", TROUBADOUR_DB_PATH=str(db),
                TROUBADOUR_UPLOAD_ROOT=str(upl),
                TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
                TROUBADOUR_SANDBOX_MODE="elastic",
                TROUBADOUR_IMAGE_TURNS="1",
                TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS="127.0.0.1",
                TROUBADOUR_ALLOW_PRIVATE_LLM_ENDPOINTS="none",
                TROUBADOUR_ENV_FILE="", TROUBADOUR_CRON_ENABLED="false",
                TROUBADOUR_NIGHTLY_ENABLED="false",
                TROUBADOUR_HEARTBEAT_ENABLED="false",
                TROUBADOUR_DISK_FLOOR_GB="1")
            proc = subprocess.Popen(
                [sys.executable, "-m", "server.main"], env=env, cwd=ROOT,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            pg = None
            try:
                for _ in range(120):
                    time.sleep(0.25)
                    try:
                        if requests.get(base + "/", timeout=1).ok:
                            break
                    except requests.RequestException:
                        pass
                c = ctx.browser.new_context(
                    viewport=ctx.size, service_workers="block",
                    reduced_motion="reduce")
                ctx._ctxs.append(c)
                c.add_cookies([{"name": "tb_session", "value": cookie,
                                "url": base}])
                pg = c.new_page()
                pg.goto(base, wait_until="domcontentloaded")
                pg.wait_for_selector(".composer__ta")
                pg.fill(".composer__ta", "What colour was the first photo?")
                pg.press(".composer__ta", "Enter")
                pg.get_by_text("The earlier picture was red.", exact=False).wait_for(
                    timeout=30000)
                pg.wait_for_selector(".bubble--agent", timeout=10000)
                api = requests.Session()
                api.post(base + "/api/login", json={
                    "email": "image-replay@example.test",
                    "password": "journey-pass-1"}, timeout=10).raise_for_status()
                ev = api.get(f"{base}/api/chats/{cid}/events?after=0",
                             timeout=10).json()
                types = [(e.get("type"), e.get("payload", {})) for e in ev]
                calls = [p.get("name") for t, p in types if t == "tool_call"]
                listing = next((json.loads(p.get("output", "[]"))
                                for t, p in types if t == "tool_result"
                                and '"in_window"' in str(p.get("output", ""))), None)
                red_row = next((r for r in (listing or []) if r.get("id") == red["id"]), {})
                blue_row = next((r for r in (listing or []) if r.get("id") == blue["id"]), {})
                reopens = [p for t, p in types if t == "tool_result"
                           and "re-sent" in str(p.get("output", ""))]
                visual = [p for t, p in types if t == "status"
                          and p.get("text") == "Chat image reopened"]
                answer = [p for t, p in types if t == "assistant_message"
                          and "earlier picture was red" in p.get("text", "")]
                check("tools list and reopen executed",
                      "chat.attachments" in calls
                      and "chat.show_attachment" in calls
                      and bool(reopens) and bool(visual))
                check("earlier photo outside window, latest inside",
                      red_row.get("in_window") is False
                      and blue_row.get("in_window") is True and len(listing or []) == 2)
                red_seen = [img for rec in _PixelProvider.seen
                            for img in rec["images"] if img["color"] == "red"]
                blue_seen_in_ask = [img for rec in _PixelProvider.seen
                                    if rec["human"] and "first photo" in rec["human"]
                                    for img in rec["images"] if img["color"] == "blue"]
                check("model received recovered red pixels in the ask",
                      bool(red_seen) and not blue_seen_in_ask)
                check("answer came from pixels and is shown",
                      bool(answer) and "red" in pg.inner_text(".chat__inner").lower())
                check("no new upload row",
                      len(api.get(f"{base}/api/chats/{cid}/events?after=0",
                                  timeout=10).json()) == len(ev)
                      and listing is not None and len(listing) == 2)
                ctx.shot(pg, "recovered")

                def attachment_count():
                    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                    try:
                        return con.execute("SELECT COUNT(*) FROM attachments").fetchone()[0]
                    finally:
                        con.close()
                count_before = attachment_count()

                # Unreadable branch: the stored photo bytes are gone.
                (upl / "red.png").unlink()
                pg.fill(".composer__ta", "Please reopen the first photo.")
                pg.press(".composer__ta", "Enter")
                pg.get_by_text("I could not read that picture.", exact=False).wait_for(
                    timeout=30000)
                pg.locator(".actgroup > summary").last.press("Enter")
                pg.get_by_text("could not be read", exact=False).first.wait_for(
                    timeout=10000, state="visible")
                ev2 = api.get(f"{base}/api/chats/{cid}/events?after=0",
                              timeout=10).json()
                failed = [e for e in ev2 if e.get("type") == "tool_result"
                          and "could not be read" in str(e.get("payload", {}).get("output"))]
                status_bad = [e for e in ev2 if e.get("type") == "status"
                              and "could not be read" in e.get("payload", {}).get("text", "")]
                last_images = [img for rec in _PixelProvider.seen[-2:]
                               for img in rec["images"]]
                check("unreadable capture reported as a status",
                      bool(failed) and bool(status_bad) and not last_images)
                check("unreadable capture adds no attachment",
                      attachment_count() == count_before == 2)
                ctx.shot(pg, "unreadable")
            finally:
                if pg is not None:
                    pg.close()
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
    failed = [n for n, ok in checks if not ok]
    return not failed, (f"{len(checks)} checks" if not failed
                        else "failed: " + ", ".join(failed[:6]))
