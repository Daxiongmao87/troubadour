"""Account routes: register, login, logout, who-am-I.

Split from server/routes.py (file-size rule) because this is the part that
guards the front door: the registration policy, the per-client throttles on
sign-ups and wrong passwords, and the session cookie's flags
(server/security.py owns the counters).
"""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import config, onboarding, security
from .auth import user_from_request
from .db import StoreError, WriteFencedError
from .deps import store

router = APIRouter(prefix="/api")


def _err(status: int, detail: str):
    return JSONResponse({"detail": detail}, status_code=status)


# Only these public validation messages may cross the account boundary.
_ACCOUNT_ERRORS = (
    "email and password must be text",
    "invalid email",
    "password must be at least 6 characters",
    "registration is closed on this server",
    "email already registered",
    "setup is unavailable, sign in or ask the operator",
    "check your setup code or ask the operator for a new one",
    "setup changed in another window, reload to continue",
    "agent_name must be at most 40 characters",
    "an invite link is required to create an account",
    "this invite link is not valid",
    "this invite link was revoked",
    "this invite link has already been used",
    "this invite link has expired",
    "this server accepts owner invites only",
    "enter an address, key and model as text",
    "profile fields must be text",
    "could not save your profile, retry to finish setup",
    "enter the full API key or leave it empty",
    "enter the API base URL without credentials, query or fragment",
    "cannot resolve the model address",
    "private model address is blocked",
    "the provider refused access, check the key and address",
    "enter the model identifier supplied by your provider",
    "connection failed, check the API address, model and tool support",
    "unexpected response, check that the API supports chat completions",
    "no valid tool call received, try another model with tool support",
)

def _err_or_raise(exc: Exception, status: int):
    """Answer ``status`` for ``exc`` -- unless it is a fence refusal (#97).

    A WriteFencedError must reach the app-level handler that answers
    503 with Retry-After; the register route catches bare Exception
    around its Store write and would otherwise swallow it into a 400.
    """
    if isinstance(exc, WriteFencedError):
        raise exc
    if isinstance(exc, StoreError):
        for message in _ACCOUNT_ERRORS:
            if str(exc) == message:
                return _err(status, message)
        if "private or local" in str(exc) or "private or non-public" in str(exc):
            return _err(status, "private or local model addresses require server approval")
        if "hostname" in str(exc):
            return _err(status, "cannot resolve the model address")
    return _err(status, "could not complete this account request")


def _is_https(request: Request) -> bool:
    """Did this request arrive over TLS, here or at a proxy in front?"""
    return (request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").lower() == "https")


def _set_cookie(resp, token, request: Request):
    """The session cookie: HttpOnly, SameSite=Lax, Secure over https."""
    secure = {"true": True, "false": False}.get(config.COOKIE_SECURE,
                                                _is_https(request))
    resp.set_cookie(config.COOKIE_NAME, token, httponly=True,
                    samesite="lax", path="/", secure=secure,
                    max_age=config.SESSION_TTL_S)


def _client(request: Request) -> str:
    return request.client.host if request.client else "?"


@router.post("/register", status_code=201)
def register(body: dict, request: Request):
    body = body or {}
    mode = store.registration_mode()
    if mode == "closed":
        return _err(403, "registration is closed on this server")
    who = _client(request)
    if security.signups.blocked(who):
        return _err(429, "too many sign-ups from here; try again later")
    invite = str(body.get("invite") or "").strip()
    try:
        if mode in ("invite-owner", "invite-user"):
            if not invite:
                return _err(403, "an invite link is required to create an account on this server")
            uid = store.create_user_with_invite(
                body.get("email", ""),
                body.get("password", ""),
                invite,
                require_owner_creator=(mode == "invite-owner"),
            )
        elif invite:
            uid = store.create_user_with_invite(
                body.get("email", ""), body.get("password", ""), invite,
                require_owner_creator=False,
            )
        else:
            uid = store.create_user(body.get("email", ""),
                                    body.get("password", ""), _public=True)
    except Exception as exc:  # StoreError
        msg = str(exc)
        status = 403 if "invite" in msg.lower() else 400
        return _err_or_raise(exc, status)
    security.signups.hit(who)
    onboarding.seed(store, uid)
    resp = JSONResponse({"email": body.get("email", "").lower().strip()},
                        status_code=201)
    _set_cookie(resp, store.new_session(uid), request)
    return resp


@router.post("/login")
def login(body: dict, request: Request):
    email = str(body.get("email", "")).lower().strip()
    key = f"{_client(request)}|{email}"
    if security.login_failures.blocked(key):
        return _err(429, "too many failed sign-in attempts; try again in a "
                         "few minutes")
    row = store.get_user_by_email(email)
    if not store.check_password(row, body.get("password", "")):
        security.login_failures.hit(key)
        return _err(401, "invalid email or password")
    security.login_failures.clear(key)
    resp = JSONResponse({"email": row["email"]})
    _set_cookie(resp, store.new_session(row["id"]), request)
    return resp


@router.post("/logout")
def logout(request: Request):
    store.drop_session(request.cookies.get(config.COOKIE_NAME, ""))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(config.COOKIE_NAME, path="/")
    return resp


@router.get("/me")
def me(request: Request):
    user = user_from_request(request)
    s = store.settings_get(user["id"])
    return {"email": user["email"],
            "setup_step": store.server_config_get(f"setup_step_{user['id']}"),
            "role": user.get("role", "member"),
            "is_owner": user.get("role") == "owner",
            "agent_name": s["agent_name"],
            "agent_avatar": s.get("agent_avatar"),
            "scrolling_headlines_days": s["scrolling_headlines_days"],
            "scrolling_headlines": s["scrolling_headlines"],
            "scrolling_headlines_chars": s["scrolling_headlines_chars"],
            "show_feed_count": s["show_feed_count"],
            "fresh": store.is_fresh(user["id"])}


@router.post("/setup/claim")
def setup_claim(body: dict, request: Request):
    who = _client(request)
    if security.signups.blocked(who):
        return _err(429, "too many sign-ups from here, try again later")
    try:
        uid = store.claim_setup(body.get("code"), body.get("email"), body.get("password"))
    except StoreError as exc:
        return _err_or_raise(exc, 400)
    security.signups.hit(who)
    onboarding.seed(store, uid)
    response = JSONResponse({"ok": True}, status_code=201)
    _set_cookie(response, store.new_session(uid), request)
    return response


@router.post("/setup/{step}")
def setup_continue(step: str, body: dict, request: Request):
    from .setup_model import model_settings, model_ids, probe, setup_connection
    user = user_from_request(request)
    uid = user["id"]
    stage = store.server_config_get(f"setup_step_{uid}")
    if user.get("role") != "owner" or not stage:
        return _err(403, "sign in as the owner who started setup")
    try:
        if stage == "model" and step in ("discover", "model"):
            cfg = model_settings(body)
            with setup_connection(cfg) as connection:
                if step == "discover":
                    return {"models": model_ids(connection)}
                info = probe(connection)
            store.settings_put(uid, {k: cfg[k] for k in ("model", "base_url", "api_key")},
                               _setup="model")
            return info
        if stage == "profile" and step == "profile":
            name = body.get("agent_name", "")
            if not isinstance(name, str):
                return _err(400, "enter a name or skip this step")
            store.settings_put(uid, {"agent_name": name} if name.strip() else {},
                               _setup="profile", _profile=body)
            return {"ok": True}
    except StoreError as exc:
        return _err_or_raise(exc, 400)
    return _err(409, "setup changed in another window, reload to continue")
