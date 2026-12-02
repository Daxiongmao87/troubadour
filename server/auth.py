"""Auth dependency: session cookie -> user dict."""
from fastapi import HTTPException, Request

from . import config
from .deps import store


def user_from_request(request: Request):
    token = request.cookies.get(config.COOKIE_NAME)
    user = store.session_user(token)
    if user is None:
        raise HTTPException(status_code=401, detail="not signed in")
    return user


def user_from_headers(headers) -> dict | None:
    """Cookie parsing for websocket scopes (no exception)."""
    raw = headers.get("cookie") or ""
    token = None
    for part in raw.split(";"):
        name, _, value = part.strip().partition("=")
        if name == config.COOKIE_NAME:
            token = value
            break
    return store.session_user(token)
