"""One host-issued claim, including two separate SQLite connections."""
import secrets
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.db import Store, StoreError


def refused(fn):
    try:
        fn()
    except StoreError:
        return True
    return False


def check(ok, what):
    print("PASS" if ok else "FAIL", what)
    assert ok


with tempfile.TemporaryDirectory() as tmp:
    path = str(Path(tmp) / "setup.db")
    db = Store(path)
    password = secrets.token_urlsafe()
    email = "first@example.invalid"
    now = db._now()
    check(refused(lambda: db.issue_setup(now)), "reject already expired claim")
    token = db.issue_setup(now + 60)
    check(token not in db.server_config_get("owner_setup"), "only a digest stored")
    check(db.registration_mode() == "closed", "ordinary registration closed")
    check(refused(lambda: db.create_user(email, password, _public=True)), "stale public signup blocked")
    check(refused(lambda: db.claim_setup("wrong", email, password)), "invalid code")
    check(refused(lambda: db.claim_setup(token, "invalid", password)), "invalid account rolls back")
    original = db._now
    db._now = lambda: now + 60
    check(refused(lambda: db.claim_setup(token, email, password)), "expiry boundary")
    db._now = original
    replacement = db.issue_setup(now + 120)
    check(refused(lambda: db.claim_setup(token, email, password)), "replacement invalidates old code")
    second = Store(path)

    def compete(pair):
        store, address = pair
        return refused(lambda: store.claim_setup(replacement, address, password))

    with ThreadPoolExecutor() as pool:
        outcomes = list(pool.map(compete, [(db, email), (second, "other@example.invalid")]))
    check(sorted(outcomes) == [False, True], "exactly one owner wins the claim")
    check(db._conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1, "one account")
    check(not db.server_config_get("owner_setup"), "consumed code erased")
    check(refused(lambda: db.issue_setup(now + 120)), "existing install cannot be claimed")
    check(refused(lambda: db.claim_setup(replacement, email, password)), "no replay")

from unittest.mock import patch
import socket
from server.setup_model import model_settings, setup_connection

with patch("socket.getaddrinfo", return_value=[
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]):
    cfg = model_settings({"base_url": "https://provider.example:8443/v1"})
    with setup_connection(cfg) as pinned:
        check(pinned["base_url"] == "https://8.8.8.8:8443/v1", "connection uses validated numeric address")
        session = pinned["_http"]
        check(session.headers["Host"] == "provider.example:8443" and not session.trust_env,
              "preserve virtual host without environment proxy or credentials")
        pool = session.get_adapter("https://").poolmanager.connection_pool_kw
        check(pool["server_hostname"] == pool["assert_hostname"] == "provider.example",
              "TLS checks provider identity")
    with patch("socket.getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.12", 443))]):
        def changed():
            with setup_connection(cfg):
                raise AssertionError("address changed after validation")
        check(refused(changed), "reject private DNS change before connecting")

from server.storage.base import _valid_email
check(_valid_email("a@b.c.d") and _valid_email("a@b..c"), "multi-dot domains")
check(not any(_valid_email(x) for x in ("name", "@b.c", "a@.b", "a@b.", "a@b.c@d", "a b@c.d",
                                          "a@b" + "." * 50000 + " ")), "invalid email shapes")
from server.account_routes import _err_or_raise
for failure in (RuntimeError("internal detail"), StoreError("unexpected internal detail")):
    check(b"internal detail" not in _err_or_raise(failure, 400).body, "hide unexpected server details")
