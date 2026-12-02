"""Static delivery for web/: revalidate on every load, gzip the text.

Audit R-2. Starlette's StaticFiles sends ``Last-Modified`` and ``ETag``
but no ``Cache-Control``, so a browser may apply *heuristic freshness*
(a fraction of the file's age) and keep running last week's app.js
against this week's API -- the "regressions everywhere" class that
only a hard refresh clears. ``no-cache`` still lets the browser keep
the bytes; it just asks first, and an unchanged file answers 304.

Compression is applied to this mount only (not the whole app): the API
streams uploads and range-served media that must stay byte-exact.
"""
from __future__ import annotations

from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

#: The one cache policy for every first-party static asset.
CACHE_CONTROL = "no-cache"


class RevalidatingStatic(StaticFiles):
    """StaticFiles whose every response carries ``Cache-Control``."""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = CACHE_CONTROL
        return resp


def web_app(directory):
    """The mountable static app: revalidating files, gzipped text."""
    return GZipMiddleware(RevalidatingStatic(directory=directory,
                                             html=True),
                          minimum_size=1024)
