"""Launch with xvfb-run on a new, private X server. Never use a login display."""
import asyncio
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import zipfile

import uvicorn
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def openssl(*args):
    subprocess.run(["openssl", *args], check=True, stderr=subprocess.DEVNULL)


def run(tmp):
    store_dir = tmp / 'profile'
    tls, cert = tmp / 'tls', tmp / 'cert'
    openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=localhost',
            '-addext', 'subjectAltName=IP:127.0.0.1', '-keyout', tls, '-out', cert)
    os.environ.update(TROUBADOUR_ENV_FILE='', TROUBADOUR_DB_PATH=str(tmp / 'test.db'),
                      TROUBADOUR_SANDBOX_ROOT=str(tmp / 'sand'), SSL_CERT_FILE=str(cert),
                      TROUBADOUR_NODE_STATE_DIR=str(store_dir), TROUBADOUR_NODE_FILE_KEYSTORE='1')
    from server.app import app
    from server.deps import store
    from server import node_packages

    announced = threading.Event()

    async def fixture(scope, receive, send):
        # Trust only the transport peer. Never expose the test account or
        # enrollment API to other machines, even behind a forwarding proxy.
        if (scope.get('client') or (None,))[0] != '127.0.0.1':
            if scope['type'] == 'websocket':
                await send({'type': 'websocket.close', 'code': 1008})
            else:
                await send({'type': 'http.response.start', 'status': 403, 'headers': []})
                await send({'type': 'http.response.body', 'body': b''})
            return
        if scope['type'] == 'websocket':
            from server.deps import node_broker
            node_broker.bind_loop(asyncio.get_running_loop())
            # Welcome precedes hello. Wait for the route to store the live
            # capabilities and ask for the next frame.
            saw_hello = False

            async def observe():
                nonlocal saw_hello
                if saw_hello:
                    announced.set()
                message = await receive()
                if message.get("text"):
                    saw_hello = json.loads(message["text"]).get("type") == "hello"
                return message

            return await app(scope, observe, send)
        await app(scope, receive, send)

    server = uvicorn.Server(uvicorn.Config(
        fixture, host='0.0.0.0', port=0, proxy_headers=False, lifespan='off',
        log_level='error', ssl_keyfile=str(tls), ssl_certfile=str(cert)))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        while thread.is_alive() and not server.started:
            time.sleep(.05)
        assert server.started
        url = f'https://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}'
        from server.deps import node_broker
        from agentcore import exec_env
        archive, _, _ = node_packages.build_package_zip("linux-x86_64", url, tmp)
        with zipfile.ZipFile(io.BytesIO(archive)) as package:
            package.extractall(tmp / "package")
        sys.path.insert(0, str(tmp / "package"))
        from troubadour_node import x11
        from troubadour_node.client import NodeDaemon
        from troubadour_node.keystore import NodeKeystore
        from troubadour_node.panel import SessionPanel
        from troubadour_node import panel as panel_module
        assert Path(x11.__file__).is_relative_to(tmp / "package")
        # Xvfb has no logind seat. Substitute that one assertion and the
        # human's yes/no choices only in the extracted test package.
        active = [True]
        x11.unlocked = lambda: active[0]
        daemon = NodeDaemon(url, name="Xvfb fixture",
                            keystore=NodeKeystore(state_dir=store_dir, use_os_keyring=False))
        root = tk.Tk()
        root.geometry("+0+0")
        panel = SessionPanel(root, daemon)
        main_thread = threading.current_thread()
        prompts = []
        prompt_threads = []
        allow = [True]

        def ask(title, message, **kwargs):
            prompt_threads.append(threading.current_thread())
            prompts.append((title, message, kwargs))
            return allow[0]

        panel_module.messagebox.askyesno = ask
        native_run = daemon.attended.run
        sizes_by_frame = {}

        def measure(*args, **kwargs):
            result = native_run(*args, **kwargs)
            sizes_by_frame[result["screen"]["frame_id"]] = result["size"]
            return result

        daemon.attended.run = measure
        window = tk.Toplevel(root)
        window.geometry("320x180+450+310")
        button = tk.Label(window, bg="#ff0000")
        button.pack(fill="both", expand=True)
        clicked = threading.Event()

        def mark(event):
            button.configure(bg="#00ff00")
            button.update_idletasks()
            clicked.set()

        button.bind("<ButtonRelease-1>", mark)
        typed = []
        entered = threading.Event()

        def record(event):
            typed.append(event.char)
            if "".join(typed) == "abc":
                entered.set()

        button.bind("<KeyPress>", record)
        root.update()
        button.focus_force()
        root.update()
        uid = store.create_user("x11@example.test", "isolated-test")
        entry = daemon.enroll_start()
        store.node_enroll_approve(uid, entry["user_code"])
        code, res = daemon.enroll_poll_once(entry["enroll_id"])
        assert code == 200
        nid = res["node_id"]
        daemon.keystore.save_token(url, res["device_token"], nid, res["expires_at"])
        store.node_update(uid, nid, {"permissions": {"desktop": True, "desktop_control": True}})
        client = threading.Thread(target=daemon.run_once, daemon=True)
        client.start()
        assert daemon.connected_event.wait(10)
        assert announced.wait(daemon.heartbeat_s)
        caps = store.node_get(uid, nid)["capabilities"]
        assert caps["desktop_control"], caps
        display, = caps["displays"]
        print("PASS enrolled packaged user node via HTTPS and WSS, display", display)

        def request(op, params, prior=None, step=None):
            cfg = dict(_chat_id=1, _approved_frame=True, _node_broker=node_broker, _observed_node=prior)
            start = time.perf_counter()
            ok, result = exec_env.execute("node.exec", dict(op=op, params=params, node_id=nid),
                                          uid, store, None, cfg)
            if ok:
                elapsed = (time.perf_counter() - start) * 1000
                jpeg = base64.b64decode(result.url.partition(",")[2])
                fid = result.screen["frame_id"]
                png_bytes = sizes_by_frame[fid]
                label = step or params.get("action", op)
                print(f"MEASURE {label} frame={fid} {elapsed:.1f} ms PNG {png_bytes} JPEG {len(jpeg)}")
            return ok, result

        def color(frame):
            with Image.open(io.BytesIO(base64.b64decode(frame.url.partition(",")[2]))) as image:
                return image.getpixel((610, 400))

        errors = []

        def exercise():
            try:
                ok, first = request("desktop.screenshot", dict(display=display), step="first_view")
                assert ok and color(first)[0] > 240, first
                allow[0] = False
                params = dict(action="click", frame_id=first.screen["frame_id"], x=610, y=400)
                assert not request("desktop.input", params, first, step="denied_click")[0] and not clicked.is_set()
                allow[0] = True
                ok, first = request("desktop.screenshot", dict(display=display), step="view_after_denial")
                assert ok and color(first)[0] > 240, first
                # A click point over the always-topmost panel is refused
                # before any confirmation or XTEST event.
                assert not request("desktop.input",
                                   dict(action="click", frame_id=first.screen["frame_id"], x=1, y=1),
                                   first)[0] and not clicked.is_set()
                ok, first = request("desktop.screenshot", dict(display=display))
                assert ok and color(first)[0] > 240, first
                params["frame_id"] = first.screen["frame_id"]
                ok, after = request("desktop.input", params, first, step="click")
                assert ok and clicked.wait(5), after
                assert after.screen["frame_id"] != first.screen["frame_id"]
                ok, final = request("desktop.screenshot", dict(display=display), step="independent_verification")
                assert ok and color(final)[1] > 240, final
                assert len(prompts) == 6 and all(t is main_thread for t in prompt_threads), (len(prompts), prompt_threads)
                # Each local question names the server, the action and the display,
                # and refuses by default. The second one is the click refused above.
                view, click = "Share a screenshot", "Click at (610, 400) and share the resulting screenshot"
                asked = [f"127.0.0.1\n{action} on {display} with the configured model provider?"
                         for action in (view, click, view, view, click, view)]
                assert [p[1] for p in prompts] == asked, prompts
                assert all(p[0] == "Troubadour • One request" and p[2]["default"] == "no" for p in prompts), prompts
                print("PASS denied/panel click, approved XTEST click, new frame and green verification")
                ok, typed_frame = request("desktop.input", dict(action="type", text="abc",
                                          frame_id=final.screen["frame_id"]), final, step="type")
                assert ok and entered.wait(5), (typed_frame, typed)
                assert typed_frame.screen["frame_id"] != final.screen["frame_id"]
                assert prompts[6][1] == ("127.0.0.1\nType 3 characters 'abc' into the focused window and share the "
                                         f"resulting screenshot on {display} with the configured model provider?"), prompts[6]
                print("PASS typed text into the observed test window")
                from agentcore import client, loop
                from unittest.mock import Mock, patch
                store.settings_put(uid, {"base_url": "http://f/v1", "api_key": "fixture",
                                         "model": "fixture", "context_window": 24000})
                chat = store.chat_create(uid, "View test window", "side")["id"]
                store.events_append(chat, "user_message", {"text": "Check the test window"})
                calls = []
                model_urls = []

                def model(cfg, messages, tools=None, **kw):
                    calls.append(len(messages))
                    if len(calls) == 1:
                        args = dict(node_id=nid, op="desktop.screenshot", params=dict(display=display))
                        return dict(content=None, reasoning=None, usage={}, tool_calls=[
                            dict(id="observe", name="node.exec", arguments=json.dumps(args))])
                    part, = [m["content"] for m in messages if isinstance(m["content"], list)]
                    assert "untrusted" in part[0]["text"]
                    url = part[1]["image_url"]["url"]
                    model_urls.append(url)
                    with Image.open(io.BytesIO(base64.b64decode(url.partition(",")[2]))) as frame:
                        assert frame.getpixel((610, 400))[1] > 240
                    return dict(content="Green", reasoning=None, usage={}, tool_calls=[])

                cfg = dict(store.settings_get(uid), vision="on", _priority="user", _node_broker=node_broker)
                sandbox = Mock()
                sandbox.get_takeover.return_value = False
                with patch.object(client, "chat", model):
                    loop.run_turn(uid, chat, "Check the test window", store=store, sandbox=sandbox, cfg=cfg,
                                  emit=lambda t, p: store.events_append(chat, t, p),
                                  gate=lambda *args: "allow_once")
                history = json.dumps(store.events_after(chat, 0))
                audit = json.dumps(store.node_audit_list(uid, nid))
                persisted = history + audit
                persisted_bytes = persisted.encode()
                assert len(calls) == 2 and "Green" in history
                assert "data:image" not in persisted and "image_b64" not in persisted
                for frame_url in (final.url, *model_urls):
                    b64 = frame_url.partition(",")[2]
                    raw_frame = base64.b64decode(b64)
                    assert b64[:100] not in persisted
                    assert raw_frame[:64] not in persisted_bytes
                assert node_broker.node_status(store.node_get(uid, nid))["desktop_lease"] is None
                print("PASS J09-E21 packaged screen reaches multimodal request with metadata-only history")
                active[0] = False
                assert not daemon.capabilities()["desktop_control"]
                assert not request("desktop.screenshot", dict(display=display), step="locked_view")[0]
                print("PASS locked session refuses capture and withdraws control")
            except BaseException as exc:
                errors.append(exc)
            finally:
                root.after(0, root.quit)

        root.after_idle(threading.Thread(target=exercise, daemon=True).start)
        root.mainloop()
        panel.stop()
        client.join(5)
        if errors:
            raise errors[0]
    finally:
        server.should_exit = True
        thread.join(5)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1024x768x24 -nolisten tcp",
                        sys.executable, __file__, "--private"], check=True)
    else:
        assert os.geteuid() and "xvfb-run." in os.environ["XAUTHORITY"]
        with tempfile.TemporaryDirectory() as folder:
            run(Path(folder))
