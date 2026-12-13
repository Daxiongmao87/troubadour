"""Profile retry, permission checks and setup request transport (#151)."""
import secrets
import socket
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import client
from server import config
from server.db import Store, StoreError
from server.setup_model import model_ids, setup_connection


def profile(tmp):
    store = Store(str(tmp / "setup.db"))
    token = store.issue_setup(store._now() + 60)
    uid = store.claim_setup(token, "setup@example.invalid", secrets.token_urlsafe())
    store.settings_put(uid, {}, _setup="model")
    step = f"setup_step_{uid}"
    values = {"identity": "An editor.", "preferences": "Use short paragraphs."}
    original = store.memory_write

    def fail_second(owner, name, text):
        if name == "USER":
            raise OSError("simulated write failure")
        original(owner, name, text)

    with patch.object(store, "memory_write", fail_second):
        try:
            store.settings_put(uid, {"agent_name": "Editor"}, _setup="profile", _profile=values)
        except StoreError:
            pass
        else:
            raise AssertionError("failed memory write marked profile complete")
    assert store.server_config_get(step) == "profile"
    assert store.settings_get(uid)["agent_name"] != "Editor"
    print("PASS profile error keeps setup open and rolls back agent name")
    store.settings_put(uid, {"agent_name": "Editor"}, _setup="profile", _profile=values)
    assert not store.server_config_get(step)
    for key, name in (("identity", "IDENTITY"), ("preferences", "USER")):
        assert store.memory_read(uid, name).count(values[key]) == 1
    print("PASS retry saves each profile entry exactly once")
    try:
        store.settings_put(uid, {}, _setup="profile", _profile={"identity": "stale"})
    except StoreError:
        pass
    else:
        raise AssertionError("stale profile accepted")
    assert "stale" not in store.memory_read(uid, "IDENTITY")
    print("PASS losing setup request never writes memory")


def transport():
    cfg = {"base_url": "https://provider.example/v1", "_block_private_llm": True,
           "model": "test-setup", "api_key": "", "timeout": None}
    records = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
    with patch("socket.getaddrinfo", return_value=records), setup_connection(cfg) as pinned:
        with patch.object(pinned["_http"], "send") as send:
            send.return_value.status_code = 307
            send.return_value.__enter__.return_value.status_code = 307
            assert model_ids(pinned) == []
            client._post(pinned, [], [], False)
            assert client._probe_capabilities(pinned, None)["vision"] is None
            assert [c.args[0].method for c in send.call_args_list] == ["GET", "POST", "GET"]
            assert all(c.kwargs["allow_redirects"] is False for c in send.call_args_list)
            print("PASS discovery, tool probe and capability lookup disable redirects")

    private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.12", 443))]
    with patch("socket.getaddrinfo", return_value=private):
        with patch.object(config, "ALLOWED_PRIVATE_LLM_HOSTS", ("provider.example",)):
            with setup_connection(cfg) as allowed:
                assert allowed["base_url"] == "https://192.168.1.12:443/v1"
        with patch.object(config, "ALLOWED_PRIVATE_LLM_HOSTS", ("other.example",)):
            try:
                with setup_connection(cfg):
                    raise AssertionError("unlisted hostname accepted")
            except StoreError:
                pass
        print("PASS exact operator hostname exception without trusting other hostnames")


if __name__ == "__main__":
    transport()
    with tempfile.TemporaryDirectory() as tmp, patch.object(config, "SANDBOX_ROOT", tmp):
        profile(Path(tmp))
