"""Run from a private benchmark directory containing the pinned candidate files."""
import concurrent.futures
import json
import re
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

SPOKEN = [
    'Open the project and show me the last message.',
    'Remind me to call the doctor tomorrow afternoon.',
    'Check the Docker container logs and restart the Python server.',
    'Review the GitHub pull request and verify the checksum.',
]
MOON = Path('sherpa-onnx-moonshine-tiny-en-int8')
ZIP = Path('sherpa-onnx-zipformer-small-en-2023-06-26')
TINY = Path('sherpa-onnx-whisper-tiny.en')


def decode(model, path):
    import numpy as np
    from sherpa_onnx import OfflineRecognizer as ASR

    if model == 'moonshine':
        recognizer = ASR.from_moonshine(*[str(MOON / f) for f in (
            'preprocess.onnx', 'encode.int8.onnx', 'uncached_decode.int8.onnx',
            'cached_decode.int8.onnx', 'tokens.txt')])
    elif model == 'zipformer':
        recognizer = ASR.from_transducer(
            *[str(ZIP / (x + '-epoch-99-avg-1.int8.onnx'))
              for x in ('encoder', 'decoder', 'joiner')], str(ZIP / 'tokens.txt'))
    elif model == 'whisper':
        recognizer = ASR.from_whisper(*[str(TINY / ('tiny.en-' + f)) for f in (
            'encoder.int8.onnx', 'decoder.int8.onnx', 'tokens.txt')])
    else:
        raise ValueError(model)
    with wave.open(path) as f:
        assert (f.getframerate(), f.getsampwidth(), f.getnchannels()) == (16000, 2, 1)
        pcm = np.frombuffer(f.readframes(f.getnframes()), dtype='<i2')
    stream = recognizer.create_stream()
    stream.accept_waveform(16000, pcm.astype(np.float32) / 32768)
    recognizer.decode_stream(stream)
    print(stream.result.text)


def words(s):
    return re.findall('[a-z0-9]+', s.lower())


def errors(reference, actual):
    hypothesis = words(actual)
    row = list(range(len(hypothesis) + 1))
    for i, word in enumerate(words(reference), 1):
        new = [i]
        for j, got in enumerate(hypothesis, 1):
            new.append(min(row[j] + 1, new[-1] + 1, row[j-1] + (word != got)))
        row = new
    return row[-1]


def measure(model, sample):
    path, reference = sample
    cmd = [sys.executable, __file__, 'decode', model, str(path)]
    if model == 'cpp':
        cmd = ['cpp/build/bin/whisper-cli', '-m', 'ggml-tiny.en.bin',
               '-t', '1', '-nt', '-np', '-f', str(path)]
    with tempfile.TemporaryDirectory() as tmp:
        rss = Path(tmp) / 'rss'
        start = time.monotonic()
        actual = subprocess.check_output(
            ['/usr/bin/time', '-f', '%M', '-o', str(rss), *cmd], text=True).strip()
        duration = time.monotonic() - start
        return dict(seconds=duration, kib=int(rss.read_text()), text=actual,
                    errors=errors(reference, actual), words=len(words(reference)))


def run(models, root):
    data = TINY / 'test_wavs'
    samples = []
    for line in (data / 'trans.txt').read_text().splitlines():
        name, text = line.split(maxsplit=1)
        if name in ('0.wav', '1.wav'):
            samples.append((data / name, text))
    assert len(samples) == 2
    for i, text in enumerate(SPOKEN):
        path = root / f'{i}.wav'
        raw = subprocess.check_output(['espeak', '-v', 'en-us', '--stdout', text])
        subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', 'pipe:0', '-ar',
                        '16000', '-ac', '1', str(path)], input=raw, check=True)
        samples.append((path, text))
    for model in models:
        for workers in (1, 2):
            with concurrent.futures.ThreadPoolExecutor(workers) as pool:
                start = time.monotonic()
                results = list(pool.map(lambda s: measure(model, s), samples))
                elapsed = time.monotonic() - start
            print(json.dumps(dict(model=model, workers=workers, elapsed=elapsed,
                                  results=results)), flush=True)


if __name__ == '__main__':
    if sys.argv[1:2] == ['decode']:
        decode(*sys.argv[2:])
    else:
        with tempfile.TemporaryDirectory() as tmp:
            run(sys.argv[1:] or ['zipformer', 'moonshine', 'whisper', 'cpp'], Path(tmp))
