"""Grant only the signed-in account's reviewed package, from a fresh status."""
import os
from unittest.mock import patch

import requests
from journey_kit import Env
from test_extension_runtime import MANIFEST, install

with patch.dict(os.environ, TROUBADOUR_EXTENSION_IMAGE="sha256:" + "1" * 64,
                TROUBADOUR_EXTENSION_OUTPUT_BYTES="1024",
                TROUBADOUR_EXTENSION_MAX_CPU_MILLIS="1000",
                TROUBADOUR_EXTENSION_MAX_MEMORY_BYTES="268435456",
                TROUBADOUR_EXTENSION_MAX_PROCESSES="8",
                TROUBADOUR_EXTENSION_MAX_SECONDS="10"):
    env = Env().start()
try:
    first = install(env.store, env.uid)
    second = install(env.store, env.uid, manifest=MANIFEST.replace("1.0.0", "2.0.0"))
    other = env.store.create_user("b@example.test", "fixture")
    foreign = install(env.store, other, manifest=MANIFEST.replace("example.echo", "example.foreign"))
    base = env.base + "/api/extensions"
    url = base + "/grant"
    body = {"digest": first, "enabled": True, "generation": 0}
    assert requests.post(url, json=body).status_code == 401
    with env.session() as s:
        def inventory():
            response = s.get(base + "/packages")
            response.raise_for_status()
            return response.json()

        assert s.post(url, json=body, headers={"Origin":"https://invalid.test"}).status_code == 403
        for extra in ({"user_id": other}, {"enabled": 1}, {"generation": False}, {"digest": foreign}):
            assert s.post(url, json=body | extra).status_code == 400
        assert inventory()["configured"]
        assert len(inventory()["packages"]) == 2
        assert not any(p["enabled"] for p in inventory()["packages"])
        print("PASS sign-in, origin, shape, foreign digest and private inventory")
        assert s.post(url, json=body).status_code == 200
        assert s.post(url, json=body).status_code == 409
        env.outage()
        env.recover()
        assert [p["enabled"] for p in inventory()["packages"]] == [True, False]
        print("PASS grant survives restart and rejects stale requests")
        assert s.post(url, json=body | {"digest": second, "generation": 1}).status_code == 200
        assert [p["enabled"] for p in inventory()["packages"]] == [False, True]
        assert s.post(base + "/safe", json={"safe": True}).json()["safe"]
        assert s.post(url, json=body | {"generation": 3}).status_code == 409
        assert inventory()["safe"]
        print("PASS version replacement and suspension")
finally:
    env.stop()
