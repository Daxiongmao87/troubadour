# CPU speech recognition comparison (#160)

Moonshine Tiny in sherpa-onnx is the leading candidate for the next English
server trial. It tied whisper.cpp on total word errors, with much lower
observed time to first complete transcript. Zipformer used less memory than
Moonshine but made more errors. None of the four reliably understood the
technical requests. Do not treat the resulting text as permission to run a
command. This study changes no shipping defaults.

## Measurements

Each cell with two values gives one worker followed by two concurrent
workers. These are cold processes on a shared Linux x86-64 CPU, with one
inference thread per process. Other work ran on the host throughout. Timings
include process startup and reading model files from a potentially warm file
cache. The sample is too small to set a production latency target.

| Engine and English model | Word errors / 102 | Technical errors / 19 | Median seconds per clip | Seconds for six clips | Peak MiB per process |
| --- | ---: | ---: | ---: | ---: | ---: |
| sherpa-onnx Zipformer Small int8 | 21 | 11 | 5.43 / 4.59 | 33.08 / 17.35 | 222.5 / 222.4 |
| sherpa-onnx Moonshine Tiny int8 | 10 | 8 | 4.31 / 5.58 | 34.86 / 21.13 | 295.8 / 293.5 |
| sherpa-onnx Whisper tiny.en int8 | 13 | 10 | 6.31 / 5.71 | 44.43 / 22.57 | 335.9 / 334.1 |
| whisper.cpp Whisper tiny.en | 10 | 7 | 36.63 / 42.51 | 234.49 / 134.90 | 170.7 / 170.6 |

All 48 decodes completed. Each engine produced identical text across the
two worker counts. Peak resident memory is the largest single child value
from GNU time, excluding the driver. The two-worker figures do not measure
aggregate memory. This compares deployment combinations, including model
precision and runtime startup costs. It cannot isolate the effect of the
inference engine.

The [driver](bench.py) uses two read-speech examples and reference texts
from the Whisper archive, then four eSpeak English clips including two
technical requests. It lowercases text, extracts alphanumeric words and
counts insertions, deletions and substitutions. The technical column counts
all errors on the last two clips. For example, both Moonshine and
whisper.cpp heard “knocker” in place of “Docker”. Before selecting a
production package, measure real microphone and non-speech inputs,
multilingual coverage, warm latency, aggregate memory and contention with
an agent workload. No agent inference ran as part of this benchmark.

## Reproduction

In a disposable directory use Python 3.11.15, NumPy 2.4.6, sherpa-onnx and
sherpa-onnx-core 2.0.4, GNU time, eSpeak 1.48.15 and FFmpeg 6.1.1.
Download these [sherpa-onnx model archives](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models)
and the [Whisper model](https://huggingface.co/ggerganov/whisper.cpp/blob/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-tiny.en.bin).
Check the SHA-256 digests before extraction. Leave the original directory
names in place. The digests below identify the inputs to this experiment.

```text
c8bff1091c26c49731cddbcd60ef18061142ea11523df1b73bf1b14451b9c15e  sherpa-onnx-zipformer-small-en-2023-06-26.tar.bz2
2bd6cf965c8bb3e068ef9fa2191387ee63a9dfa2a4e37582a8109641c20005dd  sherpa-onnx-whisper-tiny.en.tar.bz2
d5fe6ec4334fef36255b2a4010412cad4c007e33103fec62fb5d17cad88086f2  sherpa-onnx-moonshine-tiny-en-int8.tar.bz2
921e4cf8686fdd993dcd081a5da5b6c365bfde1162e72b08d75ac75289920b1f  ggml-tiny.en.bin
```

Build [whisper.cpp v1.9.6](https://github.com/ggml-org/whisper.cpp/tree/96ec4d9823e9d0211944172da35f9f29134af990)
in the same directory with the checkout named `cpp`. Copy the driver beside
the archives and run it in the prepared Python environment.

```sh
cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF
cmake --build cpp/build --target whisper-cli
OPENBLAS_NUM_THREADS=1 python bench.py
```

The [sherpa-onnx runtime](https://github.com/k2-fsa/sherpa-onnx) and
Zipformer archive README specify Apache 2.0. The English Moonshine archive
includes the Useful Sensors MIT license. [OpenAI Whisper](https://github.com/openai/whisper#license)
and whisper.cpp use MIT. Preserve the relevant notices when packaging.
No weights, recordings, binaries or new application dependencies ship here.
