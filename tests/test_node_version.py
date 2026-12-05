"""A downloaded node reports the release it came from (troubadour-ops#7, version sync).

The server stamps pyproject.toml's version into each node package's
instance.json. The daemon must report that version when it enrolls and in its
hello, so Settings -> Nodes shows the real release after a version bump, not
the daemon's built-in fallback. Standard library only.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "nodes"))

from server.node_packages import build_package_zip  # noqa: E402
from troubadour_node import VERSION, client  # noqa: E402
from troubadour_node.keystore import NodeKeystore  # noqa: E402
from troubadour_node.ws_proto import WebSocketClosed  # noqa: E402

RESULTS: list[bool] = []
SENT: list[dict] = []  # frames the daemon sent over the fake WebSocket
RELEASE = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}".rstrip())


class FakeWS:
    """Stands in for SimpleWSClient: records what the daemon sends, then closes."""

    def __init__(self, *_args, **_kwargs):
        self.closed = False

    def connect(self):
        return None

    def send_json(self, frame):
        SENT.append(frame)

    def recv_json(self):
        raise WebSocketClosed(1000, "test done")

    def close(self):
        self.closed = True


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tbnodever-"))

    data, _name, _meta = build_package_zip("linux-x86_64", "https://tb.example.test", tmp / "data")
    instance = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("instance.json"))
    check("package instance.json carries pyproject's version",
          instance.get("version") == RELEASE, f"{instance.get('version')!r} vs {RELEASE!r}")
    packaged = client.node_version(instance)
    check("node_version reads the package's version", packaged == RELEASE, repr(packaged))
    check("node_version falls back to VERSION without one",
          client.node_version({"server_url": "https://x"}) == VERSION
          and client.node_version({"version": "  "}) == VERSION)

    # Pretend the release moved on from the daemon's fallback.
    bumped = "9.8.7"
    sent_bodies: list[dict] = []

    def fake_http_json(url, body, tls_verify=True, timeout=15.0):
        sent_bodies.append(body)
        return 200, {"enroll_id": "e", "user_code": "C", "verification_url": "u"}

    real_http, real_ws = client._http_json, client.SimpleWSClient
    client._http_json, client.SimpleWSClient = fake_http_json, FakeWS
    try:
        ks = NodeKeystore(state_dir=tmp / "ks", use_os_keyring=False)
        daemon = client.NodeDaemon("https://tb.example.test", name="n", keystore=ks,
                                   version=client.node_version({"version": bumped}))
        daemon.enroll_start()
        check("enrollment reports the package version",
              bool(sent_bodies) and sent_bodies[-1].get("version") == bumped,
              repr(sent_bodies[-1].get("version") if sent_bodies else None))

        ks.save_token("https://tb.example.test", "tbn_test", 1)
        daemon.run_once()
        hello = [f for f in SENT if f.get("type") == "hello"]
        check("hello reports the package version",
              bool(hello) and hello[0].get("version") == bumped,
              repr(hello[0].get("version") if hello else None))

        plain = client.NodeDaemon("https://tb.example.test", keystore=ks)
        check("a daemon given no version reports VERSION", plain.version == VERSION)
    finally:
        client._http_json, client.SimpleWSClient = real_http, real_ws

    failed = RESULTS.count(False)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
