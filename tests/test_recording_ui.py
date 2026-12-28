"""#159 real MediaRecorder and uploads with Chromium's synthetic microphone."""
import json
import math
import tempfile
import wave
from array import array
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright


def seed(store, uid, chat):
    store.claim_greeting(uid)
    store.settings_put(uid, {"context_window": 32768})


def run(browser, width, dark):
    env = Env(seed=seed, steps=[{"content": "Audio received."}]).start()
    ctx = browser.new_context(viewport={"width": width, "height": 812},
                              permissions=["microphone"], service_workers="block",
                              color_scheme="dark" if dark else "light")
    try:
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        errors, uploads, messages = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda r: uploads.append(r.url) if r.url.endswith("/api/uploads") else None)
        page.on("websocket", lambda ws: ws.on("framesent", lambda f: messages.append(json.loads(f))
                                               if "user_message" in f else None))
        page.goto(env.base, wait_until="networkidle")
        page.evaluate("dark => setTheme(dark)", dark)
        shots = Path(__file__).resolve().parents[1] / "shots"
        shots.mkdir(exist_ok=True)
        # The default is Voice without opening any menu. General audio is an
        # optional device preference, changed in Settings and persisted over reload.
        if dark:
            page.evaluate("nav('settings')")
            page.get_by_role("button", name="Recording", exact=True).click(timeout=3000)
            pref = page.get_by_label("Recording profile")
            assert pref.input_value() == "voice"
            pref.select_option("general")
            page.screenshot(path=shots / f"recording-preference-{width}-{dark}.png")
            page.reload(wait_until="networkidle")
            page.evaluate("nav('settings')")
            page.get_by_label("Recording profile").wait_for()
            assert page.get_by_label("Recording profile").input_value() == "general"
            page.evaluate("nav('chat')")
        box = page.locator(".composer__ta")
        text = "What is this sound?" if dark else ""
        box.fill(text)
        page.locator(".composer__file").set_input_files({
            "name": "unsupported.flac", "mimeType": "audio/flac", "buffer": b"invalid"})
        assert not page.locator(".attach-chip").count() and not uploads, "unsupported audio staged"
        page.evaluate("""() => {
          const open = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
          navigator.mediaDevices.getUserMedia = options => {
            window.captureOptions = options.audio;
            return open(options);
          };
          window.MediaRecorder = class extends MediaRecorder {
            constructor(...args) { super(...args); window.testRecorder = this; }
          };
        }""")
        if dark:
            page.locator(".composer__file").set_input_files({
                "name": "clip.ogg", "mimeType": "audio/ogg", "buffer": b"local audio fixture"})
            page.get_by_text("clip.ogg", exact=False).wait_for()
        page.get_by_role("button", name="Record audio").click()
        assert not page.get_by_label("Recording profile").count(), "mic opened a chooser"
        assert not page.get_by_role("button", name="Start recording").count(), "second start required"
        page.get_by_role("button", name="Stop recording").wait_for()
        assert page.evaluate("captureOptions.channelCount.ideal") == (2 if dark else 1)
        assert page.evaluate("captureOptions.sampleRate.ideal") == (48000 if dark else 24000)
        assert page.evaluate("captureOptions.noiseSuppression") == (not dark)
        assert page.evaluate("captureOptions.autoGainControl") == (not dark)
        assert page.evaluate("captureOptions.echoCancellation") == (not dark)
        page.evaluate("testRecorder.dispatchEvent(new Event('error'))")
        page.get_by_text("Recording interrupted.", exact=False).wait_for()
        page.wait_for_function("testRecorder.stream.getTracks().every(t => t.readyState === 'ended')")
        assert not page.locator(".recording audio").count() and box.input_value() == text
        page.screenshot(path=shots / f"interrupted-{width}-{dark}.png")
        page.get_by_role("button", name="Retry recording").click()
        for attempt in range(2):
            page.get_by_role("button", name="Stop recording").wait_for()
            page.wait_for_function("() => document.querySelector('.recording time')?.textContent > '0:00'")
            # A flat line cannot span both halves of the input range.
            page.wait_for_function("""() => {
              const c = document.querySelector('.recording canvas');
              const ctx = c.getContext('2d');
              const lit = y => ctx.getImageData(0, y, c.width, 1).data.some((v, i) => i % 4 === 3 && v);
              return lit(18) && lit(26);
            }""")
            assert page.locator(".recording canvas").is_visible()
            assert page.locator(".composer__send").is_disabled()
            box.press("Enter")
            page.screenshot(path=shots / f"record-{width}-{dark}.png")
            page.get_by_role("button", name="Stop recording").press("Enter")
            player = page.locator(".recording audio")
            player.wait_for()
            assert player.evaluate("audio => audio === document.activeElement"), "review focus"
            player.evaluate("audio => audio.play()")
            player.evaluate("audio => audio.pause()")
            assert box.input_value() == text and not uploads and not messages
            if attempt == 0:
                if dark:
                    page.get_by_role("button", name="Re-record").click()
                else:
                    page.get_by_role("button", name="Delete recording").click()
                    assert not player.count()
                    page.get_by_role("button", name="Record audio").click()
        page.screenshot(path=shots / f"listen-{width}-{dark}.png")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if dark:
            page.route("**/api/uploads", lambda r: r.abort(), times=1)
            box.press("Enter")
            page.get_by_text("Audio not sent.", exact=False).wait_for()
            assert player.is_visible() and box.input_value() == text and not messages
        page.get_by_role("button", name="Send message").click()
        page.get_by_text("Audio received.", exact=True).first.wait_for()
        assert len(uploads) == (3 if dark else 1)
        assert len(messages) == 1 and messages[0]["text"] == text
        assert len(messages[0]["attachments"]) == (2 if dark else 1)
        assert not player.count() and not errors, errors
        page.evaluate("""() => {
          const open = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
          navigator.mediaDevices.getUserMedia = async options => {
            const stream = await open(options);
            window.captured = stream.getAudioTracks()[0];
            return stream;
          };
        }""")
        page.get_by_role("button", name="Record audio").click()
        page.get_by_role("button", name="Stop recording").wait_for()
        page.evaluate("document.querySelector('.composer').remove()")
        page.wait_for_function("() => captured.readyState === 'ended'")
        assert not errors, errors
        print("PASS", width, dark, "waveform, review, retry, local staging, send and mic release")
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        sound = Path(tmp) / "tone.wav"
        with wave.open(str(sound), "wb") as out:
            out.setparams((1, 2, 48000, 0, "NONE", ""))
            tone = array("h", (int(23500 * math.sin(2 * math.pi * 440 * i / 48000))
                               for i in range(48000)))
            out.writeframes(tone.tobytes())
        browser = pw.chromium.launch(args=["--use-fake-device-for-media-stream",
                                           "--use-fake-ui-for-media-stream",
                                           f"--use-file-for-fake-audio-capture={sound}"])
        for w in (375, 1280):
            for theme in (False, True):
                run(browser, w, theme)
        browser.close()
