"""Guest-only English transcription. Read one recording from stdin."""
import fcntl
import json
from pathlib import Path
import subprocess
import sys

RATE = 16000
SECOND = 2 * RATE
BLOCK = 16 * SECOND
MODEL = Path(__file__).parent / "model"
DECODE = ["/usr/bin/ffmpeg", "-v", "error", "-xerror", "-protocol_whitelist", "pipe",
          "-format_whitelist", "wav,ogg,flac,mp3,aac,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2",
          "-i", "pipe:0", "-map", "0:a:0", "-ar", str(RATE), "-ac", "1", "-f", "s16le", "pipe:1"]


def blocks(pipe):
    # Keep up to a second with the preceding block to avoid a tiny final fragment.
    pending = pipe.read(BLOCK + SECOND)
    while pending:
        if len(pending) < BLOCK + SECOND:
            yield pending
            return
        yield pending[:BLOCK]
        pending = pending[BLOCK:] + pipe.read(BLOCK)


def transcribe(pipe):
    import numpy as np
    import sherpa_onnx

    recognizer = None
    words = []
    for block in blocks(pipe):
        samples = np.frombuffer(block, dtype="<i2")
        if not samples.any():
            continue
        if recognizer is None:
            recognizer = sherpa_onnx.OfflineRecognizer.from_moonshine(
                *[str(MODEL / name) for name in (
                    "preprocess.onnx", "encode.int8.onnx", "uncached_decode.int8.onnx",
                    "cached_decode.int8.onnx", "tokens.txt")])
        stream = recognizer.create_stream()
        stream.accept_waveform(RATE, samples.astype(np.float32) / 32768)
        recognizer.decode_stream(stream)
        if stream.result.text.strip():
            words.append(stream.result.text.strip())
    return " ".join(words)


def main():
    # Create in the container writable layer, never lock a shared image inode.
    with Path(__file__).with_suffix(".lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 75
        with subprocess.Popen(DECODE, stdout=subprocess.PIPE) as decoder:
            try:
                text = transcribe(decoder.stdout)
            finally:
                decoder.stdout.close()
            if decoder.wait():
                return 1
        print(json.dumps({"text": text}))
        return 0


if __name__ == "__main__":
    sys.exit(main())
