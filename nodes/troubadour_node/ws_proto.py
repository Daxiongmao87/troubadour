"""Minimal zero-dependency RFC 6455 WebSocket client (stdlib only) (#80).

Allows the downloaded Troubadour Remote Node bundle to connect over outbound
``ws://`` or verified ``wss://`` on stock Python 3.11+ across Linux, macOS,
and Windows without installing any third-party packages.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import ssl
import struct
import threading
from urllib.parse import urlsplit

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class WebSocketClosed(RuntimeError):
    def __init__(self, code: int = 1000, reason: str = ""):
        super().__init__(f"websocket closed ({code}): {reason}")
        self.code = code
        self.reason = reason


class SimpleWSClient:
    """Thread-safe outbound RFC 6455 client supporting JSON text frames & ping/pong."""

    def __init__(self, url: str, headers: dict[str, str] | None = None,
                 tls_verify: bool = True, timeout: float = 15.0):
        self.url = url
        self.headers = dict(headers or {})
        self.tls_verify = tls_verify
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._buf = bytearray()
        self.closed = False

    def connect(self) -> None:
        parts = urlsplit(self.url)
        if parts.scheme not in ("ws", "wss"):
            raise ValueError(f"unsupported ws scheme: {parts.scheme}")
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme == "wss" else 80)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        raw_sock = socket.create_connection((host, port), timeout=self.timeout)
        if parts.scheme == "wss":
            ctx = ssl.create_default_context()
            if not self.tls_verify:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        else:
            sock = raw_sock
        self._sock = sock

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_hdr = f"{host}:{port}" if parts.port else host
        req_lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host_hdr}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        for k, v in self.headers.items():
            req_lines.append(f"{k}: {v}")
        req = ("\r\n".join(req_lines) + "\r\n\r\n").encode("utf-8")
        sock.sendall(req)

        # Read HTTP 101 handshake response
        while b"\r\n\r\n" not in self._buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("server closed connection during WS handshake")
            self._buf.extend(chunk)
        head_end = self._buf.index(b"\r\n\r\n")
        head_bytes = bytes(self._buf[:head_end])
        del self._buf[: head_end + 4]
        head_lines = head_bytes.decode("latin-1").split("\r\n")
        if not head_lines or " 101 " not in head_lines[0]:
            raise ConnectionError(f"WS handshake refused: {head_lines[0] if head_lines else ''}")
        hdrs = {}
        for line in head_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        expected = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        if hdrs.get("sec-websocket-accept") != expected:
            raise ConnectionError("invalid Sec-WebSocket-Accept header")
        sock.settimeout(None)

    def _read_exact(self, n: int) -> bytes:
        assert self._sock is not None
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise WebSocketClosed(1006, "connection closed")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self.closed or self._sock is None:
            raise WebSocketClosed(1006, "socket closed")
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._send_lock:
            self._sock.sendall(bytes(header) + mask + masked)

    def send_json(self, obj: dict) -> None:
        self._send_frame(0x1, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def recv_json(self) -> dict:
        while True:
            b1, b2 = self._read_exact(2)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            data = self._read_exact(length)
            if masked:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:  # Close
                code = struct.unpack("!H", data[:2])[0] if len(data) >= 2 else 1000
                reason = data[2:].decode("utf-8", errors="replace") if len(data) > 2 else ""
                self.close()
                raise WebSocketClosed(code, reason)
            if opcode == 0x9:  # Ping -> reply Pong
                self._send_frame(0xA, data)
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode == 0x1:  # Text
                return json.loads(data.decode("utf-8"))

    def close(self, code: int = 1000) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            if self._sock is not None:
                try:
                    self._send_frame(0x8, struct.pack("!H", code))
                except Exception:
                    pass
                self._sock.close()
        except Exception:
            pass
