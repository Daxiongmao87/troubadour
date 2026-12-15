"""Exercise provisional suffixes at actual StreamRound and ChatStreams boundaries."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore.streaming import StreamRound
from server.streams import ChatStreams


def run(parts, discard=False):
    frames = []
    streams = ChatStreams()
    stream = StreamRound(lambda kind, payload: frames.append(streams.frame(1, kind, payload)), lambda: None)
    for part in parts:
        if part:
            stream(part)
    stream.end(discard=discard)
    assert stream.text("text") == "".join(parts)
    if not discard:
        assert "".join(f.get("text", "") for f in frames) == stream.text("text")
    return frames


opening = "Before\n```openui\n"
partial = 'root = Card([Text("Hi'
ending = '")])\n```\n'
frames = run([opening, partial, ending])
assert frames[1]["openui"][0]["suffix"] == ""
assert frames[2]["openui"][0]["suffix"] == '")])'
assert frames[-2]["openui"][0]["state"] == "closed"
assert frames[-1]["openui"][0]["suffix"] is None
assert run([opening + partial])[-1]["openui"][0]["state"] == "incomplete"
assert not run([opening + partial], True)[-1].get("openui")
print("PASS opening, speculative closure, reconciliation, interruption and discard")

cases = [opening + partial + ending, opening + partial + '🌒\\u000a' + ending,
         opening + 'root = Text("a\n```\nb")\n```\n', opening + "x = F([# ) ]\n])\n```",
         opening + "F(]\\n", opening + 'T("abc\\', "~~~openui\r\nx\r\n~~~~",
         "````md\n" + opening + partial + ending + "````\n",
         (opening + partial + ending) * 2, opening + "root = Text('a') // ]\n```"]
total = 0
for source in cases:
    prefixes = {i: run([source[:i]])[1].get("openui") for i in range(1, len(source)+1)}
    final = run([source])[-1].get("openui")
    for i in range(len(source)+1):
        frames = run([source[:i], source[i:]])
        offset = 0
        for frame in frames[1:-1]:
            offset += len(frame["text"])
            assert frame.get("openui") == prefixes[offset], (source, i, offset, frame)
        assert frames[-1].get("openui") == final
        total += 1
print("PASS", total, "split points including intermediate frames")
assert not run([cases[7]])[-1].get("openui")
assert run([cases[4]])[-1]["openui"][0]["state"] == "invalid"
assert run([cases[5]])[1]["openui"][0]["suffix"] is None
assert len(run([cases[8]])[-1]["openui"]) == 2
print("PASS literal wrappers, malformed syntax, partial escape and multiple blocks")
