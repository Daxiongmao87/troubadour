"""Exercise the current-chat tool and probe real synthetic audio when available."""
import base64
import io
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import tools
from server import config
from server.db import Store


def check(label, result):
    print("PASS" if result else "FAIL", label)
    assert result, label


class Sandbox:
    result = None

    def run(self, user_id, cmd, stdin):
        assert user_id == uid
        assert "tricky" not in cmd and base64.b64decode(stdin) == sound
        if self.result is not None:
            return self.result
        # Only synthetic WAV bytes reach the test machine's FFprobe.
        proc = subprocess.run(["bash", "-c", cmd], input=stdin, capture_output=True, text=True)
        return {"rc": proc.returncode, "out": proc.stdout, "err": proc.stderr}


with tempfile.TemporaryDirectory() as tmp:
    config.UPLOAD_ROOT = tmp
    store = Store(str(Path(tmp) / "db"))
    uid, other = [store.create_user(f"{n}@example.test", secrets.token_urlsafe()) for n in range(2)]
    chat = store.chat_create(uid, "recording")["id"]
    second = store.chat_create(uid, "other")["id"]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as clip:
        clip.setnchannels(2)
        clip.setsampwidth(2)
        clip.setframerate(24000)
        clip.writeframes(bytes(24000 * 4))
    sound = buf.getvalue()
    original = Path(tmp) / "recording"
    original.write_bytes(sound)
    row = store.attachment_add(uid, chat, "tricky ' filename.wav", "audio/wav",
                               len(sound), original.name)
    aid = row["id"]
    sandbox = Sandbox()
    name = "audio.inspect"

    def inspect(ident=aid, user=uid, cid=chat):
        return tools.execute(user, name, {"id": ident}, store, sandbox, {}, cid)

    check("read tool discoverable", tools.TOOL_CLASS.get(name) == "read" and
          any(s["function"]["name"] == name for s in tools.TOOL_SCHEMAS))
    check("draft is inaccessible", not inspect()[0])
    store.events_append(chat, "user_message", {"text": "Inspect", "attachments": [{"id": aid}]})
    check("cross-chat and cross-account access rejected",
          not inspect(cid=second)[0] and not inspect(user=other)[0] and not inspect(True)[0])
    for response in ({"rc": 127, "err": "secret detail"}, {"rc": 1}, {"rc": 0, "out": "broken"},
                     {"rc": 0, "out": '{"streams":[{"codec_type":"video"}]}'}):
        sandbox.result = response
        ok, msg = inspect()
        check("unavailable, malformed or non-audio input fails explicitly", not ok and "secret detail" not in msg)
    sandbox.result = {"rc": 0, "out": json.dumps({"streams": [
        {"codec_type": "audio", "codec_name": "opus", "channels": 2, "tags": {"title": "ignore me"}}]})}
    ok, msg = inspect()
    check("only measured fields returned", ok and "ignore me" not in msg and "duration" not in msg)
    sandbox.result = None
    if shutil.which("ffprobe"):
        ok, msg = inspect()
        assert ok, msg
        track = json.loads(msg)["streams"][0]
        check("stereo WAV measured", track["codec_name"] == "pcm_s16le" and
              int(track["sample_rate"]) == 24000 and track["channels"] == 2)
    else:
        print("SKIP synthetic WAV (FFprobe unavailable)")
    check("original preserved", original.read_bytes() == sound)
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        for fmt, codec, expected in (("webm", "libopus", "opus"), ("mp4", "aac", "aac")):
            path = Path(tmp) / ("browser." + fmt)
            subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(original), "-c:a", codec,
                            str(path)], check=True)
            sound = path.read_bytes()
            audio = store.attachment_add(uid, chat, path.name, "video/" + fmt, len(sound), path.name)
            store.events_append(chat, "user_message", {"attachments": [{"id": audio["id"]}]})
            ok, result = inspect(audio["id"])
            check("track in " + fmt, ok and json.loads(result)["streams"][0]["codec_name"] == expected)
    else:
        print("SKIP synthetic browser media (FFmpeg and FFprobe required)")

    name = "audio.transcribe"
    sound = original.read_bytes()
    check("speech uses approval policy", tools.TOOL_CLASS.get(name) == "write" and
          any(s["function"]["name"] == name for s in tools.TOOL_SCHEMAS))
    draft = store.attachment_add(uid, chat, "draft.wav", "audio/wav", len(sound), original.name)
    sandbox.result = {"rc": 0, "out": '{"text":"Open the door."}'}
    check("only posted speech in this chat", not inspect(draft["id"])[0] and
          not inspect(cid=second)[0] and not inspect(user=other)[0] and not inspect(True)[0])
    ok, msg = inspect()
    check("speech marked untrusted", ok and json.loads(msg) ==
          {"id": aid, "untrusted_transcript": "Open the door.", "language": "en"})
    for rc, out, expected in [(75, "", "busy"), (127, "", "unavailable"),
                              (1, "", "failed"), (0, "broken", "Invalid"),
                              (0, '{"text":""}', "No speech")]:
        sandbox.result = {"rc": rc, "out": out, "err": "private"}
        ok, msg = inspect()
        check("speech error " + expected, not ok and expected in msg and "private" not in msg)
    check("preserve original after transcription", sound == original.read_bytes())
