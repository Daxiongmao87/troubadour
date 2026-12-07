"""Global HTTP error contract: every failure is JSON with a string detail.

Why this module exists (audit R-1): handlers used to translate failures
one route at a time. The routes that forgot -- goal and idea creation --
answered a bare-text 500, and FastAPI's own 422 carries a *list* of
dicts, which web/app.js ``api()`` turned into the toast "[object
Object]". Three handlers make the contract structural:

* :class:`~server.db.StoreError` -> 404 when the message says "not
  found", else 400. The store raises it for every validation failure.
* :class:`~server.db.WriteFencedError` -> 503 with a Retry-After header:
  a write refused while an update's write fence is active (#97).
* request validation -> 422 with ONE human string naming the field.
* anything else -> 500 ``{"detail": "internal error"}``. The traceback
  goes to the log (uvicorn prints it when the handler re-raises); the
  client never sees paths, SQL or exception text.
"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import security
from .db import StoreError, WriteFencedError

#: Location prefixes that name the transport, not the field.
_TRANSPORT = {"body", "query", "path", "header", "cookie"}


def validation_detail(errors: list[dict]) -> str:
    """One readable sentence for the first validation error.

    ``json_invalid`` is the client sending a broken body; every other
    type names a field through its ``loc`` tail.
    """
    first = errors[0] if errors else {}
    if first.get("type") == "json_invalid":
        return "request body is not valid JSON"
    field = ".".join(str(p) for p in first.get("loc", ())
                     if p not in _TRANSPORT)
    if first.get("type") == "missing":
        return f"missing {field}" if field else "missing a required value"
    return f"invalid {field}" if field else "invalid request"


def install(app: FastAPI) -> None:
    """Register the four handlers on ``app``."""

    @app.exception_handler(WriteFencedError)
    async def _write_fenced(_request: Request, exc: WriteFencedError):
        # #97: a write refused by the update fence is a 503 with
        # Retry-After, not a 400: the request is fine, the server is
        # briefly not accepting writes. A dedicated handler (not a
        # branch of the StoreError one) because WriteFencedError is
        # deliberately not a StoreError -- see its docstring.
        return JSONResponse(
            {"detail": str(exc)},
            status_code=503,
            headers={"Retry-After": str(exc.retry_after_s)},
        )

    @app.exception_handler(StoreError)
    async def _store_error(_request: Request, exc: StoreError):
        msg = str(exc)
        status = 404 if "not found" in msg else 400
        return JSONResponse({"detail": msg}, status_code=status)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": validation_detail(exc.errors())},
                            status_code=422)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, _exc: Exception):
        return JSONResponse({"detail": "internal error"}, status_code=500,
                            headers=security.default_headers(request.url.path))
