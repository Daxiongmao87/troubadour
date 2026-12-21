"""J06: the goal form and row menu must persist the choices they offer."""
import os
from pathlib import Path
import sys
import tempfile

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
results = []


def check(name, ok):
    results.append(ok)
    print("PASS" if ok else "FAIL", name)


with tempfile.TemporaryDirectory() as tmp:
    os.environ.update(TROUBADOUR_DB_PATH=tmp + "/db", TROUBADOUR_SANDBOX_ROOT=tmp + "/sand",
                      TROUBADOUR_ENV_FILE="")
    from server import config, routes

    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    store = routes.store
    owner = store.create_user("one@example.org", "test-password")
    other = store.create_user("two@example.org", "test-password")
    client.cookies.set(config.COOKIE_NAME, store.new_session(owner))
    data = {"title": "Read", "subtitle": "Chapter one", "done": True}
    gid = client.post("/api/goals", json=data).json()["id"]
    url = f"/api/goals/{gid}"

    def goal():
        return client.get("/api/goals").json()[0]

    check("Done persists at creation", goal()["done"] == 1)
    move = client.post(url, json={"section": "tracking"})
    check("Move to Tracking preserves fields", move.is_success and goal()["section"] == "tracking"
          and data.items() <= goal().items())
    bad = client.patch(url, json={"section": "unknown", "title": "Lost"})
    check("invalid move changes nothing", bad.status_code == 400 and goal()["title"] == "Read")
    client.cookies.set(config.COOKIE_NAME, store.new_session(other))
    check("cannot move another user's goal",
          client.post(url, json={"section": "goal"}).status_code == 404)
    client.cookies.set(config.COOKIE_NAME, store.new_session(owner))
    check("still in Tracking", goal()["section"] == "tracking")
    move = client.patch(url, json={"section": "goal", "done": False})
    check("Move to Goals and reopen", move.is_success and goal()["section"] == "goal"
          and goal()["done"] == 0)
    from unittest.mock import patch
    for error in (routes.StoreError("private detail"), RuntimeError("private detail")):
        with patch.object(store, "goal_update", side_effect=error):
            response = client.patch(url, json={"done": True})
            check("goal errors keep internal details private",
                  response.status_code in (400, 404) and "private detail" not in response.text)
    client.close()

sys.exit(0 if all(results) else 1)
