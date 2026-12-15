"""Real synthetic audio through the fixed guest command and a mock manager."""
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import uploads, config
from test_audio_storage import clip


def check(name, ok):
    print("PASS" if ok else "FAIL", name)
    assert ok, name


with tempfile.TemporaryDirectory() as tmp, patch.object(config, "UPLOAD_ROOT", tmp):
    manager, store = Mock(), Mock()
    store.paused.return_value = False
    store.attachment_add.return_value = {"id": 1}

    def save(name, data):
        return uploads.save_attachment(store, 1, 7, name, io.BytesIO(data), manager=manager)

    def rejected(label, name, data):
        before = set(Path(tmp).rglob("*.*")) | set(Path(tmp, "1").glob("*"))
        count = store.attachment_add.call_count
        try:
            save(name, data)
        except uploads.UploadError as exc:
            check(label, "private" not in str(exc) and count == store.attachment_add.call_count and
                  before == set(Path(tmp).rglob("*.*")) | set(Path(tmp, "1").glob("*")))
        else:
            raise AssertionError("accepted " + label)

    manager.run.return_value = {"rc": 127, "err": "private"}
    rejected("missing decoder", "bad.wav", clip())
    for output in ("", "out_time_us=0\nprogress=end", "out_time_us=500000", "out_time_us=abc\nprogress=end"):
        manager.run.return_value = {"rc": 0, "out": output}
        rejected("no valid complete duration", "empty.wav", clip())
    store.paused.return_value = True
    manager.ensure.reset_mock()
    rejected("paused account", "paused.wav", clip())
    manager.ensure.assert_not_called()
    store.paused.return_value = False
    if shutil.which("ffmpeg"):
        def run(uid, cmd, stdin):
            assert uid == 1 and "hostile" not in cmd
            p = subprocess.run(["bash", "-c", cmd], input=stdin, capture_output=True, text=True)
            return {"rc": p.returncode, "out": p.stdout, "err": p.stderr}

        manager.run.side_effect = run
        rejected("renamed WAV", "wrong.mp3", clip())
        rejected("malformed stream", "bad.ogg", b"invalid")
        with patch.object(config, "MAX_MEDIA_SECONDS", 1):
            check("one second WAV", save("hostile ' &.wav", clip())["id"] == 1)
            rejected("longer than policy", "long.wav", clip(2))
        for ext, codec in [("mp3", "libmp3lame"), ("ogg", "libopus"), ("webm", "libopus"), ("mp4", "aac")]:
            cmd = ["ffmpeg", "-v", "error", "-i", "pipe:0", "-c:a", codec, "-f", ext]
            if ext == "mp4":
                cmd += ["-movflags", "frag_keyframe+empty_moov"]
            data = subprocess.check_output(cmd + ["pipe:1"], input=clip())
            check("decoded " + ext, save("clip." + ext, data)["id"] == 1)
        check("exactly five originals", len(list(Path(tmp, "1").iterdir())) == 5)
    else:
        print("SKIP real decoder probes require FFmpeg")
