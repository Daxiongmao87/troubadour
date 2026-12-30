"""#624 integration: OS denial at the capture boundary, then real MediaRecorder."""
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright


def run(browser, width, dark):
    env = Env().start()
    # No pre-granted microphone. Headless shell has no OS permission prompt;
    # inject only that denied result, then delegate to its real synthetic mic.
    ctx = browser.new_context(viewport={"width": width, "height": 812},
                              service_workers="block",
                              color_scheme="dark" if dark else "light")
    try:
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        errors, uploads = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda r: uploads.append(r.url) if r.url.endswith("/api/uploads") else None)
        page.goto(env.base, wait_until="networkidle")
        page.evaluate("dark => setTheme(dark)", dark)
        page.evaluate("nav('settings')")
        page.get_by_role("button", name="Recording", exact=True).click(timeout=3000)
        page.get_by_label("Recording profile").select_option("general")
        shots = Path(__file__).resolve().parents[1] / "shots"
        shots.mkdir(exist_ok=True)
        page.screenshot(path=shots / f"recording-preference-{width}-{dark}.png")
        page.evaluate("nav('chat')")
        box = page.locator(".composer__ta")
        box.fill("Keep this draft")
        page.locator(".composer__file").set_input_files({
            "name": "clip.ogg", "mimeType": "audio/ogg", "buffer": b"local audio fixture"})
        page.get_by_text("clip.ogg", exact=False).wait_for()
        page.evaluate("""() => {
          const open = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
          window.micContexts = [];
          const Audio = window.AudioContext;
          window.AudioContext = class extends Audio {
            constructor(...args) { super(...args); micContexts.push(this); }
          };
          window.micAttempts = [];
          window.micDenied = true;
          window.micProfiles = [];
        }""")
        # The Android shell marker controls only the help text here. The
        # native permission gate is covered separately by the Java tests.
        # NotReadableError ("Could not start audio source") is the granted-
        # but-unopenable-mic case: same panel, same retry, no discard.
        # It is raised by the Android WebView when MODIFY_AUDIO_SETTINGS is
        # missing, so the manifest and this branch are checked together.
        page.evaluate("window.micDenied = 'unavailable'")
        page.evaluate("""() => {
          const open = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
          navigator.mediaDevices.getUserMedia = async opts => {
            micProfiles.push(opts.audio.channelCount.ideal);
            try {
              if (window.micDenied === 'unavailable')
                throw new DOMException('Could not start audio source', 'NotReadableError');
              if (window.micDenied === true)
                throw new DOMException('Permission denied', 'NotAllowedError');
              const s = await open(opts);
              window.micAttempts.push('granted');
              window.captured = s.getAudioTracks()[0];
              return s;
            } catch (e) {
              window.micAttempts.push(e.name);
              throw e;
            }
          };
        }""")
        page.get_by_role("button", name="Record audio").click()
        page.wait_for_function("() => micAttempts.length === 1")
        assert page.evaluate("micAttempts") == ["NotReadableError"], page.evaluate("micAttempts")
        panel = page.locator(".recording")
        assert panel.is_visible(), "audio-source failure discarded the recording panel"
        page.get_by_text("The microphone could not be opened.", exact=False).wait_for()
        assert "Could not start audio source" not in panel.inner_text(), \
            "raw Chromium error leaked into the panel"
        assert not errors, errors
        assert "General audio" in panel.inner_text() and not panel.locator("select").count()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=shots / f"microphone-unavailable-{width}-{dark}.png")
        # The denial panel carries the Android help only when the shell
        # marker is set, as on a real device; set it before the denial leg.
        if width == 375:
            page.evaluate("window.inAndroidApp = () => 'test-shell'")
        retry = page.get_by_role("button", name="Retry microphone")
        assert retry.is_visible() and retry.evaluate("b => b === document.activeElement")
        assert box.input_value() == "Keep this draft" and not uploads
        assert page.get_by_text("clip.ogg", exact=False).is_visible()
        page.evaluate("window.micDenied = true")
        retry.click()
        page.wait_for_function("() => micAttempts.length === 2")
        assert page.evaluate("micAttempts") == ["NotReadableError", "NotAllowedError"], page.evaluate("micAttempts")
        page.get_by_text("Microphone access denied.", exact=False).wait_for()
        assert ("Android Settings" if width == 375 else "site permissions") in panel.inner_text()
        assert page.evaluate("micProfiles") == [2, 2], page.evaluate("micProfiles")
        retry.click()
        page.wait_for_function("() => micAttempts.length === 3")
        assert page.evaluate("micAttempts") == ["NotReadableError", "NotAllowedError", "NotAllowedError"], page.evaluate("micAttempts")
        page.get_by_text("Microphone access denied.", exact=False).wait_for()
        retry.click()
        page.wait_for_function("() => micAttempts.length === 4")
        assert page.evaluate("micAttempts") == ["NotReadableError"] + ["NotAllowedError"] * 3, page.evaluate("micAttempts")
        page.get_by_text("Microphone access denied.", exact=False).wait_for()
        ctx.grant_permissions(["microphone"], origin=env.base)
        page.evaluate("micDenied = false")
        retry.click()
        page.get_by_role("button", name="Stop recording").wait_for()
        assert page.evaluate("micAttempts") == ["NotReadableError"] + ["NotAllowedError"] * 3 + ["granted"], page.evaluate("micAttempts")
        assert page.evaluate("micProfiles") == [2, 2, 2, 2, 2], page.evaluate("micProfiles")
        page.wait_for_function("() => document.querySelector('.recording time')?.textContent > '0:00'")
        page.get_by_role("button", name="Stop recording").click()
        panel.locator("audio").wait_for()
        page.wait_for_function("() => captured.readyState === 'ended'")
        assert box.input_value() == "Keep this draft" and not uploads and not errors
        page.get_by_role("button", name="Delete recording").click()
        assert not panel.is_visible() and page.get_by_role("button", name="Record audio").is_enabled()
        page.evaluate("micDenied = 'unavailable'")
        page.get_by_role("button", name="Record audio").click()
        retry.wait_for()
        page.get_by_text("The microphone could not be opened.", exact=False).wait_for()
        page.get_by_role("button", name="Cancel").click()
        assert not panel.is_visible() and page.get_by_role("button", name="Record audio").is_enabled()
        assert box.input_value() == "Keep this draft" and not uploads and not errors
        print("PASS", width, dark, "unavailable, denial, repeated denial, granted real capture, review and cancel")
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-device-for-media-stream",
                                           "--use-fake-ui-for-media-stream"])
        for width in (375, 1280):
            for dark in (False, True):
                run(browser, width, dark)
        browser.close()
