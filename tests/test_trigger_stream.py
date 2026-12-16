"""Exercise the actual Unix listener with one available connection slot."""
import asyncio
from pathlib import Path
import secrets
import struct
import sys
import tempfile
import time
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import trigger_runtime as runtime


async def run(root):
    engine = Mock()
    engine.manager.root = root
    engine.store.event_receive.return_value = 7
    policy = runtime.IntakePolicy(512, 1, 1)
    service = runtime.Runtime(engine, policy)
    service.schedule = Mock()
    volume = root / "1" / "config"
    volume.mkdir(parents=True)
    await service.bind(1)

    async def send(frame, finish=False):
        reader, writer = await asyncio.open_unix_connection(volume / runtime.SOCKET)
        writer.write(frame)
        if finish:
            writer.write_eof()
        await writer.drain()
        return reader, writer

    cap = secrets.token_urlsafe().encode()
    header = struct.pack("!QQQQ", 1, len(cap), policy.payload_bytes, policy.payload_bytes)
    frame = header + cap + b"i" * policy.payload_bytes + b" " * (policy.payload_bytes - 2) + b"{}"
    try:
        # Accelerate the service clock for incomplete local writers.
        with patch.object(runtime, "INTAKE_WINDOW", .1, create=True):
            for stop in (1, 32, 32 + len(cap), len(frame) - 1, len(frame)):
                reader, writer = await send(frame[:stop])
                try:
                    assert await asyncio.wait_for(reader.read(), 2) == b""
                finally:
                    writer.close()
                await asyncio.sleep(0)
                assert not service.clients[1]
        engine.store.event_receive.assert_not_called()
        print("PASS partial header, capability, key, body and missing EOF release the slot")
        start = time.monotonic()
        reader, writer = await send(frame, True)
        assert await reader.read() == b"7\n"
        writer.close()
        engine.store.event_receive.assert_called_once()
        print("PASS full configured ID and payload in", time.monotonic() - start, "seconds")
    finally:
        await service.close()


with tempfile.TemporaryDirectory() as folder:
    asyncio.run(run(Path(folder)))
