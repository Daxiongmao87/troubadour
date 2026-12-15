"""Audio attachment lifetime and isolation (#162). No sandbox required."""
import io
import sys
import tempfile
import wave
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import config, uploads
from server.engine import Engine


def clip(seconds=1):
    data = io.BytesIO()
    with wave.open(data, 'wb') as wav:
        wav.setparams((1, 2, 24000, 0, 'NONE', ''))
        wav.writeframes(bytes(48000 * seconds))
    return data.getvalue()


def interrupted(root):
    stream = Mock()
    stream.read.side_effect = [clip(), OSError('stream stopped')]
    try:
        uploads.save_upload(1, 'partial.wav', stream)
    except OSError as exc:
        assert str(exc) == 'stream stopped'
    else:
        raise AssertionError('interruption swallowed')
    assert not list((root / '1').iterdir()), 'interrupted upload left bytes'


def collision(root):
    path = root / '1' / 'existing'
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b'original')
    with patch.object(uploads, 'ulid', return_value=path.name):
        try:
            uploads.save_upload(1, 'recording.wav', io.BytesIO(clip()))
        except FileExistsError:
            pass
    assert path.read_bytes() == b'original', 'replaced a committed upload'


def failed_insert(root):
    store = Mock()
    store.paused.return_value = False
    manager = Mock()
    manager.run.return_value = {"rc": 0, "out": "out_time_us=1000000\nprogress=end"}
    store.attachment_add.side_effect = RuntimeError('store unavailable')
    try:
        uploads.save_attachment(store, 1, 7, 'recording.wav', io.BytesIO(clip()), manager=manager)
    except RuntimeError as exc:
        assert str(exc) == 'store unavailable'
    else:
        raise AssertionError('storage error swallowed')
    assert not list((root / '1').iterdir()), 'unindexed audio retained'


def ownership(root):
    engine = Mock()
    engine.store.attachment_get.return_value = {'id': 1, 'user_id': 2, 'name': 'private.wav'}
    Engine._copy_to_sandbox(engine, 1, 7, [{'id': 1}])
    engine.store.attachment_abs_path.assert_not_called()
    engine.manager.run.assert_not_called()
    engine._emit_error_or_fenced.assert_called_once()
    assert 'private.wav' not in str(engine._emit_error_or_fenced.call_args)


if __name__ == '__main__':
    failures = []
    for test in (interrupted, collision, failed_insert, ownership):
        with tempfile.TemporaryDirectory() as directory, patch.object(config, 'UPLOAD_ROOT', directory):
            try:
                test(Path(directory))
                print('PASS', test.__name__)
            except AssertionError as exc:
                failures.append(test.__name__)
                print('FAIL', test.__name__, exc)
    sys.exit(bool(failures))
