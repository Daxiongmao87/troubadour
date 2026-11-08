"""Server package for Troubadour.

Exposes :func:`server.app.create_app`, the FastAPI factory that wires
together the REST layer (:mod:`server.routes`), the WebSocket chat layer
(:mod:`server.ws`), the sandbox desktop proxy (:mod:`server.desktop`), and
the static frontend. Build the runtime with :mod:`main`.
"""
__all__ = ["create_app", "config"]
