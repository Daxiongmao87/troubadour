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

#: sqlite3's own wording for a value too large to bind (gh #271). Matched
#: as a substring so the handler tells an unbindable id apart from the
#: other OverflowErrors this host raises for float arithmetic.
_SQLITE_INT_OVERFLOW = "too large to convert to SQLite INTEGER"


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

    @app.exception_handler(OverflowError)
    async def _id_too_large(request: Request, exc: OverflowError):
        """gh #271: an id SQLite cannot hold is an unknown id, not a 500.

        A path accepts any Python int, but SQLite's INTEGER is 64-bit, so
        binding 10**30 raises OverflowError("Python int too large to
        convert to SQLite INTEGER"). Such a value cannot name a stored
        row, so the answer is the same 404 the store raises for any
        unknown id -- with this app's own message and none of the
        exception's text.

        ONE handler for every integer-id route, so a route added later is
        covered without a catch of its own. This is the same seam #97
        uses: an exception that must not be answered where it is raised
        is re-raised to here (see routes._err_or_raise).

        OverflowError is NOT SQLite-specific -- probed on this host:
        int(1e999) raises "cannot convert float infinity to integer" and
        math.exp(1000) raises "math range error". Answering 404 for those
        would call a server-side arithmetic bug a bad id, which both
        misleads the client and hides the fault. So only the bind message
        becomes a 404; any other OverflowError keeps the 500 below, in
        this module's own JSON shape rather than by re-raising (a raise
        here would escape to ServerErrorMiddleware and lose the contract,
        and TestClient would surface the raw exception). The failure mode
        of the message match is therefore safe both ways: an unrecognised
        overflow is still a non-leaking 500, and a future rewording of
        the sqlite3 message would degrade an id 404 to that same 500 --
        no leak, and tests/test_integer_id_routes.py asserts the 404, so
        it would fail loudly rather than pass quietly.
        """
        headers = security.default_headers(request.url.path)
        if _SQLITE_INT_OVERFLOW in str(exc):
            return JSONResponse({"detail": "not found"}, status_code=404,
                                headers=headers)
        return JSONResponse({"detail": "internal error"}, status_code=500,
                            headers=headers)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, _exc: Exception):
        return JSONResponse({"detail": "internal error"}, status_code=500,
                            headers=security.default_headers(request.url.path))
