"""A minimal Chrome DevTools Protocol client over websockets.

:class:`CdpPage` drives a single chromium page target discovered from the
container's debugging endpoint. It depends only on the ``websockets``
library (the project's one non-stdlib dependency) and stdlib.

Design notes:

* **Reconnect-per-call.** Each request opens a fresh websocket to the
  page target. A CDP session attached once via ``Target.createSession``
  persists for the target's lifetime across those reconnects and is
  released on :meth:`close`. This keeps the client simple and robust to
  transient drops.
* **Snapshot is an AX tree.** :meth:`snapshot` flattens
  ``Accessibility.getFullAXTree`` into ``uid=N role "name" [value]`` lines.
  Chromium marks hidden nodes with ``ignored: true`` (and marks them
  hidden in their states/cssProperties), so skipping ignored/hidden nodes
  is both the "ignored" and the "invisible" filter. The uid map is kept
  from the last snapshot so :meth:`click` and :meth:`type_text` can resolve
  a uid to the node's ``backendDOMNodeId``.
* **No event loop.** Uses the synchronous ``websockets.sync`` client so the
  manager's blocking call site needs no asyncio.
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from typing import Any

import websockets

_SNAPSHOT_CAP = 20000
_TRUNCATION = "...truncated"


class CdpError(Exception):
    """Raised on a CDP error reply or an unreachable endpoint."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


def _http_json(url: str) -> dict:
    """GET url and decode a JSON object, raising CdpError on failure."""
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise CdpError(f"request to {url} failed: {exc.reason}") from exc
    except (json.JSONDecodeError, ConnectionError, OSError) as exc:
        raise CdpError(f"invalid response from {url}: {exc}") from exc


class CdpPage:
    """A CDP client bound to one chromium page target.

    Constructed from :meth:`~sandboxctl.manager.SandboxManager.cdp_page`.
    Do not construct directly: use the discover helper to obtain a live
    ``(ws_url, target_id)`` pair.
    """

    def __init__(
        self,
        ws_url: str,
        target_id: str,
        base_url: str,
    ) -> None:
        self._ws_url = ws_url
        self._target_id = target_id
        self._base_url = base_url
        self._session_id: str | None = None
        self._attached = False
        self._next_id = 1
        self._uid_map: dict[int, int] = {}

    # ------------------------------------------------------------------ #
    # Discovery
    # ------------------------------------------------------------------ #
    @staticmethod
    def discover(base_url: str) -> tuple[str, str]:
        """Return ``(ws_url, target_id)`` for a live page target.

        Reuses an existing open page; otherwise creates a blank one so a
        freshly started chromium still yields a usable target.
        """
        try:
            targets = _http_json(base_url + "/json")
        except (urllib.error.URLError, json.JSONDecodeError, ConnectionError):
            raise CdpError(f"CDP endpoint unreachable at {base_url}")
        if isinstance(targets, list):
            for target in targets:
                if target.get("type") == "page" and target.get(
                    "webSocketDebuggerUrl"
                ):
                    return target["webSocketDebuggerUrl"], target["id"]
        try:
            page = _http_json(base_url + "/json/new?url=about:blank")
        except urllib.error.URLError:
            page = {}
        if page.get("type") == "page" and page.get("webSocketDebuggerUrl"):
            return page["webSocketDebuggerUrl"], page["id"]
        raise CdpError(f"no usable page target at {base_url}")

    # ------------------------------------------------------------------ #
    # Public page operations
    # ------------------------------------------------------------------ #
    def navigate(self, url: str) -> dict:
        """Navigate the page to url."""
        return self._send("Page.navigate", {"url": url})

    def back(self) -> dict:
        """Go back one entry in the page's navigation history."""
        return self._send("Page.goBack", {})

    def snapshot(self) -> str:
        """Flatten the accessibility tree to visible, non-ignored nodes.

        Each node becomes ``uid=N role "name" [value]``. The uid map from
        this snapshot is retained (see :meth:`click`). Output is capped at
        ``_SNAPSHOT_CAP`` characters with ``...truncated`` appended if cut.
        """
        self._send("Accessibility.enable")
        self._send("DOM.enable")
        tree = self._send("Accessibility.getFullAXTree")
        nodes = tree.get("nodes", [])
        index = {n["nodeId"]: n for n in nodes if "nodeId" in n}
        root_id = tree.get("rootId")

        lines: list[str] = []
        uid_map: dict[int, int] = {}
        counter = {"n": 0}

        def emit(node: dict) -> None:
            counter["n"] += 1
            uid_map[counter["n"]] = node.get("backendDOMNodeId")
            name = _text(node.get("name")) or ""
            role = (node.get("role") or {}).get("value") or "generic"
            line = f'uid={counter["n"]} role "{role}" "{name}"'
            value = _text(node.get("value"))
            if value:
                line += f' "{value}"'
            lines.append(line)

        def walk(node_id) -> None:
            node = index.get(node_id)
            if not node or node.get("ignored") or _is_hidden(node):
                return
            if "\n".join(lines).__len__() + 1 >= _SNAPSHOT_CAP:
                lines.append(_TRUNCATION)
                return
            emit(node)
            for child_id in node.get("childIds", []):
                walk(child_id)

        if root_id is not None:
            walk(root_id)
        self._uid_map = uid_map
        return "\n".join(lines)

    def click(self, uid: int) -> dict:
        """Click the element identified by a snapshot uid."""
        backend = self._uid_map.get(uid)
        if backend is None:
            raise CdpError(f"no element with uid {uid} in last snapshot")
        box = self._send("DOM.getBoxModel", {"backendNodeId": backend})
        rect = box.get("geometry", {})
        x = (rect.get("left", 0) + rect.get("right", 0)) / 2
        y = (rect.get("top", 0) + rect.get("bottom", 0)) / 2
        self._send(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": x, "y": y, "button": "left",
             "clickCount": 1},
        )
        return self._send(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": x, "y": y, "button": "left",
             "clickCount": 1},
        )

    def type_text(self, uid: int, text: str) -> dict:
        """Focus the element, then insert text (focus via a click)."""
        self.click(uid)
        return self._send("Input.insertText", {"text": text})

    def scroll(self, dy: int = -600) -> dict:
        """Wheel-scroll the viewport by ``dy`` pixels (negative = up)."""
        metrics = self._send("Page.getLayoutMetrics")
        viewport = (metrics.get("layoutMetrics") or metrics).get("viewport")
        if viewport:
            x = viewport.get("x", 0) + viewport.get("width", 0) / 2
            y = viewport.get("y", 0) + viewport.get("height", 0) / 2
        else:
            x, y = 0, 0
        return self._send(
            "Input.dispatchMouseEvent",
            {"type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": dy},
        )

    def press_key(self, key: str) -> None:
        """Press and release a key (e.g. 'Return', 'Tab', 'Escape')."""
        self._send("Input.dispatchKeyEvent", {"type": "keyDown", "key": key})
        self._send("Input.dispatchKeyEvent", {"type": "keyUp", "key": key})

    def screenshot(self) -> bytes:
        """Capture the page and return the PNG bytes."""
        result = self._send("Page.captureScreenshot", {"format": "png"})
        return base64.b64decode(result.get("data", ""))

    def close(self) -> None:
        """Detach the CDP session and close our socket."""
        if not self._attached:
            return
        message = {
            "id": self._next_id,
            "sessionId": self._session_id,
            "method": "Target.closeTarget",
            "params": {"targetId": self._target_id},
        }
        self._next_id += 1
        try:
            with websockets.sync.client.connect(self._ws_url) as ws:
                ws.send(json.dumps(message))
                self._recv(ws, message["id"])
        except (OSError, websockets.exceptions.WebSocketException):
            pass
        finally:
            self._attached = False
            self._session_id = None

    # ------------------------------------------------------------------ #
    # CDP transport (reconnect-per-call)
    # ------------------------------------------------------------------ #
    def _ensure_session(self) -> None:
        """Attach a CDP session to the target, once per page lifetime."""
        if self._attached:
            return
        message = {
            "id": 999,
            "method": "Target.createSession",
            "params": {"targetId": self._target_id},
        }
        with websockets.sync.client.connect(self._ws_url) as ws:
            ws.send(json.dumps(message))
            data = self._recv(ws, 999)
        self._session_id = data["sessionId"]
        self._attached = True

    def _send(self, method: str, params: dict | None = None) -> dict:
        """Send one CDP method over a fresh websocket and return its result."""
        if not self._attached:
            self._ensure_session()
        message = {
            "id": self._next_id,
            "sessionId": self._session_id,
            "method": method,
        }
        self._next_id += 1
        if params is not None:
            message["params"] = params
        with websockets.sync.client.connect(self._ws_url) as ws:
            ws.send(json.dumps(message))
            return self._recv(ws, message["id"])

    def _recv(self, ws, expect_id: int) -> dict:
        """Read one reply whose ``id`` matches ``expect_id``; skip events."""
        while True:
            raw = ws.recv()
            data = json.loads(raw)
            if data.get("id") != expect_id:
                continue
            if "error" in data:
                err = data["error"]
                raise CdpError(
                    err.get("message", str(err)), err.get("code")
                )
            return data.get("result", {})


def _text(node: dict | None) -> str | None:
    """Return a CDP AX ``name``/``value`` object's string, or None."""
    if not node:
        return None
    value = node.get("value")
    return value if isinstance(value, str) and value else None


def _is_hidden(node: dict) -> bool:
    """True if the AX node declares itself hidden (no extra round trips)."""
    for state in node.get("states", []):
        if state.get("name") == "hidden":
            return True
    for prop in node.get("cssProperties", []):
        if prop.get("name") == "hidden" and str(
            prop.get("value", "")
        ).lower() == "true":
            return True
    return False
