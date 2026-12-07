"""gh #75 Gap 3: the cron feature ships six routes, a background loop
and three deliberate rules (#39 skip-advance, #53 busy-digest
suppression, #43 quiet-digest) with zero tests. This suite pins the
grammar, the store lifecycle, the loop's rules (against a scripted
fake store) and the route contract, plus one scheduler-fired e2e.

Every assertion is read off current source, not intent:
  grammar        server/db.py _next_run ("seconds or HH:MM" only)
  skip-advance   server/engine.py cron_loop (mark_run before paused)
  digest rules   cron_loop _wait_and_post (#53 deadline, #43 blank)
  routes         server/routes.py /crons (+ gh #74 PUT-answers-row)
"""
import os
import socket
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["TROUBADOUR_CRON_TICK_S"] = "1"   # in-process loop ticks fast

from _boot import wait_up  # noqa: E402

results = []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f" [{extra}]" if extra else ""))


def _free(port):
    for _ in range(15):
        with socket.socket() as s:
            s.settimeout(0.5)
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return
        time.sleep(1)
    raise RuntimeError(f"port {port} still busy after 15s")


# ---------------------------------------------------------------- store

def store_part():
    from server.db import Store, StoreError
    db = f"/tmp/tb_cronaudit_{os.getpid()}.db"
    st = Store(db)
    uid = st.create_user("ca@x.io", "pass-123")

    nr = st._next_run("1800")
    check("grammar: integer seconds -> now+1800", abs(nr - time.time() - 1800) < 2)
    nr = st._next_run("07:30")
    lt = time.localtime(nr)
    check("grammar: HH:MM -> next 07:30 local, within a day",
          lt.tm_hour == 7 and lt.tm_min == 30
          and time.time() < nr <= time.time() + 86400 + 2)
    for bad in ("*/5 * * * *", "abc", "", "24:00", "7:5"):
        try:
            st._next_run(bad)
            bad_ok = False
            break
        except StoreError:
            bad_ok = True
        check(f"grammar: {bad!r} rejected as StoreError", bad_ok)

    cid = st.cron_add(uid, "audit ping", "1")
    row = [c for c in st.cron_list(uid) if c["id"] == cid][0]
    check("add stores next_run and active", row["next_run"] > time.time() - 1
          and row["active"] == 1)
    check("due before interval elapses: none",
          all(c["id"] != cid for c in st.crons_due()))
    time.sleep(1.3)
    check("due after interval elapses",
          any(c["id"] == cid for c in st.crons_due()))
    # #39 skip-advance: a paused/missed occurrence must not replay a
    # backlog; disabling freezes next_run, re-enabling re-derives it.
    st.cron_update(uid, cid, active=False)
    frozen = [c for c in st.cron_list(uid) if c["id"] == cid][0]
    check("disable keeps next_run (no drain) and drops it from due",
          frozen["next_run"] <= time.time()
          and all(c["id"] != cid for c in st.crons_due()))
    st.cron_update(uid, cid, active=True)
    back = [c for c in st.cron_list(uid) if c["id"] == cid][0]
    check("re-enable re-derives next_run (no backlog replay)",
          back["next_run"] > time.time())
    nr0 = back["next_run"]
    st.cron_mark_run(cid, "60")
    adv = [c for c in st.cron_list(uid) if c["id"] == cid][0]["next_run"]
    check("mark_run advances by the spec interval",
          nr0 + 59 <= adv <= nr0 + 61, f"{nr0} -> {adv}")
    st.cron_update(uid, cid, prompt="renamed")
    part = [c for c in st.cron_list(uid) if c["id"] == cid][0]
    check("partial update rewrites prompt only",
          # cron_mark_run advances next_run from the spec it is given
          # and never rewrites the stored cron, so it is still "1".
          part["prompt"] == "renamed" and part["cron"] == "1")
    st.cron_update(uid, cid, cron="120")
    resched = [c for c in st.cron_list(uid) if c["id"] == cid][0]
    check("changing the spec recomputes next_run",
          abs(resched["next_run"] - time.time() - 120) < 2)
    # gh #69 run history: fired rows open running with their
    # trigger, close with the truth, and list newest-first.
    r1 = st.cron_run_start(cid, uid, "manual")
    r2 = st.cron_run_start(cid, uid)
    hist = st.cron_runs(uid, cid)
    check("run rows open as running with their trigger",
          len(hist) == 2 and hist[0]["id"] == r2
          and hist[0]["triggered_by"] == "scheduler"
          and hist[1]["triggered_by"] == "manual"
          and hist[0]["status"] == "running"
          and hist[0]["finished_at"] is None, f"hist={hist}")
    st.cron_run_finish(r1, "ok")
    done = [h for h in st.cron_runs(uid, cid) if h["id"] == r1][0]
    check("finish stamps status and finished_at",
          done["status"] == "ok" and done["finished_at"] is not None)
    check("finish on a gone row is a silent no-op",
          st.cron_run_finish(r1 + 100000, "ok") is False)
    st.cron_delete(uid, cid)
    try:
        st.cron_update(uid, cid, active=True)
        gone = False
    except StoreError:
        gone = True
    check("re-enabling a deleted cron raises not-found", gone)
    check("delete erases the run history too (gh #69)",
          st.cron_runs(uid, cid) == [])


# ----------------------------------------------------------------- loop

class FakeStore:
    def __init__(self, paused=False, events=None):
        self.row = {"id": 7, "user_id": 3, "prompt": "loop ping",
                    "cron": "60", "next_run": 1, "expires": None}
        self.marked, self.submits = [], []
        self.paused_flag = paused
        self.events = events or []
        self.runs, self.finished = [], []

    def crons_due(self, now=None):
        return [dict(self.row)]

    def cron_mark_run(self, cron_id, cron_spec=None):
        self.marked.append(cron_id)

    def paused(self, uid):
        return self.paused_flag

    def assistant_chat(self, uid):
        return 42

    def events_last_seq(self, chat_id):
        return 10

    def events_after(self, chat_id, after):
        return list(self.events)

    def cron_run_start(self, cron_id, uid, triggered_by="scheduler"):
        self.runs.append((cron_id, uid, triggered_by))
        self._run_seq = getattr(self, "_run_seq", 0) + 1
        return self._run_seq

    def cron_run_finish(self, run_id, status):
        self.finished.append((run_id, status))
        return True

    def settings_get(self, uid):
        # gh #12: a task runs only for an account with a model set
        return {"base_url": "http://127.0.0.1:9/v1", "model": "fake"}

    def cron_outcome(self, cron_id, status, **kw):
        # gh #12 bookkeeping, pinned in tests/test_cron_failures.py
        return {"failures": 0, "disabled": False, "previous": None}


def loop_engine(store, busy):
    from server.engine import Engine
    eng = Engine.__new__(Engine)
    eng.store = store
    eng.submit_user_message = lambda uid, cid, text, **kw: \
        store.submits.append((uid, cid, text, kw))
    eng.is_busy = lambda cid: busy
    return eng


def run_one_pass(eng, stop_after=2.5):
    from server import config
    config.CRON_ENABLED = True
    config.CRON_TICK_S = 1
    stop = threading.Event()
    t = threading.Thread(target=eng.cron_loop, args=(stop,), daemon=True)
    t.start()
    t0 = time.time()
    while time.time() - t0 < stop_after and not eng.store.marked:
        time.sleep(0.05)
    stop.set()
    t.join(3)


def loop_part():
    import server.engine as engine
    posts = []
    real_post = engine.feed_post
    engine.feed_post = lambda *a, **kw: posts.append((a, kw))
    try:
        # #39: a paused user's occurrence still advances, and fires nothing
        fs = FakeStore(paused=True)
        run_one_pass(loop_engine(fs, busy=False))
        check("#39 paused: occurrence advances without a turn",
              fs.marked == [7] and fs.submits == [],
              f"marked={fs.marked} submits={fs.submits}")
        check("#39 paused fires no run-history row (gh #69)",
              fs.runs == [], f"runs={fs.runs}")

        # #38: routine cron without explicit [notify: feed|urgent] stays silent
        fs_s = FakeStore(events=[{"type": "assistant_message",
                                  "payload": {"text": "routine check ok"}}])
        run_one_pass(loop_engine(fs_s, busy=False))
        time.sleep(0.4)
        check("#38 routine cron without [notify:] posts no Feed card",
              posts == [] and fs_s.finished == [(1, "ok")],
              f"posts={posts} finished={fs_s.finished}")

        # routing + explicit escalation: the turn is engine-sourced and
        # explicit [notify: feed] posts one unimportant digest
        fs = FakeStore(events=[{"type": "assistant_message",
                                "payload": {"text": "done the thing\n[notify: feed]"}}])
        run_one_pass(loop_engine(fs, busy=False))
        fired = (len(fs.submits) == 1 and fs.submits[0][1] == 42
                 and fs.submits[0][2] == "loop ping"
                 and fs.submits[0][3].get("source") == "engine"
                 and fs.submits[0][3].get("label") == "Scheduled task")
        check("cron fires as an engine turn into its channel",
              fired and fs.marked == [7], f"submits={fs.submits}")

        deadline = time.time() + 3
        while time.time() < deadline and not posts:
            time.sleep(0.05)
        ok = (len(posts) == 1 and posts[0][1].get("chat_id") == 42
              and posts[0][1].get("important") is False
              and posts[0][0][1:3] == ("digest", "Cron summary")
              and "done the thing" in posts[0][0][3])
        check("explicit [notify: feed] turn posts one unimportant digest (#38/#43)",
              ok, f"posts={posts}")
        check("a finished turn finalizes its run row ok (gh #69)",
              fs.finished == [(1, "ok")], f"finished={fs.finished}")

        # #53: a turn that is still running earns NO digest row, and its
        # run row stays 'running' however long it takes (no deadline).
        posts.clear()
        fs = FakeStore(events=[{"type": "assistant_message",
                                "payload": {"text": "old"}}])
        run_one_pass(loop_engine(fs, busy=True))
        time.sleep(1.6)
        check("#53 still busy: no digest harvested",
              posts == [], f"posts={posts}")
        check("still busy: the run row is not closed, nothing is timed out (gh #69)",
              fs.finished == [], f"finished={fs.finished}")

        # #43: a turn that said nothing surfaces nothing.
        posts.clear()
        fs = FakeStore(events=[{"type": "assistant_message",
                                "payload": {"text": "   "}}])
        run_one_pass(loop_engine(fs, busy=False))
        time.sleep(1.2)
        check("#43 blank answer: no digest row", posts == [],
              f"posts={posts}")
        check("a blank turn finalizes as silent (gh #69)",
              fs.finished == [(1, "silent")], f"finished={fs.finished}")

        # gh #69: an error turn closes its row as error and posts
        # no digest (partial output is not a cron summary).
        posts.clear()
        fs = FakeStore(events=[{"type": "error",
                                "payload": {"text": "boom"}}])
        run_one_pass(loop_engine(fs, busy=False))
        deadline = time.time() + 3
        while time.time() < deadline and not fs.finished:
            time.sleep(0.05)
        check("an error turn finalizes as error and posts no digest",
              posts == [] and fs.finished == [(1, "error")],
              f"posts={posts} finished={fs.finished}")
    finally:
        engine.feed_post = real_post


# --------------------------------------------------------------- routes

def start_server(port, db, cron_enabled):
    run_root = f"/tmp/tb_cronaudit_sb_{os.getpid()}"
    os.makedirs(run_root, exist_ok=True)
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app",
         "--port", str(port), "--log-level", "warning"],
        cwd=ROOT, env=dict(os.environ,
                           TROUBADOUR_DB_PATH=db,
                           TROUBADOUR_SANDBOX_ROOT=run_root,
                           TROUBADOUR_SANDBOX_MODE="elastic",
                           TROUBADOUR_CRON_ENABLED=
                           "true" if cron_enabled else "false",
                           TROUBADOUR_NIGHTLY_ENABLED="false"))


def login(s, base, email):
    r = s.post(f"{base}/api/register",
               json={"email": email, "password": "pass-123"}, timeout=10)
    assert r.status_code == 201, r.text
    _with_model(s, base)


def _with_model(s, base):
    """gh #12: a scheduled task runs only for an account with a model set."""
    r = s.put(f"{base}/api/settings", json={"base_url": "http://127.0.0.1:9/v1",
                                           "model": "fake"}, timeout=10)
    assert r.status_code == 200, r.text


def routes_part():
    import requests
    port = 8551
    _free(port)
    base = f"http://127.0.0.1:{port}"
    srv = start_server(port, f"/tmp/tb_cronaudit_r_{os.getpid()}.db",
                       False)
    try:
        wait_up(base)
        s = requests.Session()
        login(s, base, f"cr_{int(time.time())}@x.io")

        r = s.post(f"{base}/api/crons",
                   json={"prompt": "bad", "cron": "*/5 * * * *"},
                   timeout=10)
        check("POST with 5-field grammar is refused 400",
              r.status_code == 400 and "seconds or HH:MM" in r.text,
              f"{r.status_code} {r.text[:80]}")

        cid = s.post(f"{base}/api/crons",
                     json={"prompt": "route ping", "cron": "3600"},
                     timeout=10).json()["id"]
        rows = s.get(f"{base}/api/crons", timeout=10).json()
        row = [c for c in rows if c["id"] == cid][0]
        check("created cron lists with prompt and spec",
              row["prompt"] == "route ping" and row["cron"] == "3600")

        r = s.put(f"{base}/api/crons/{cid}", json={"active": False},
                  timeout=10)
        body = r.json()
        check("PUT answers with the stored row (gh #74 contract)",
              r.status_code == 200 and body.get("id") == cid
              and body.get("prompt") == "route ping"
              and "next_run" in body, f"{body}")
        row = [c for c in s.get(f"{base}/api/crons",
                                timeout=10).json()
               if c["id"] == cid][0]
        check("partial PUT keeps prompt and flips active",
              row["prompt"] == "route ping" and row["active"] == 0)

        r = s.put(f"{base}/api/crons/{cid}", json={"cron": "0 7 * * *"},
                  timeout=10)
        check("PUT with invalid spec is refused 400", r.status_code == 400)
        r = s.put(f"{base}/api/crons/{cid + 999}",
                  json={"prompt": "x"}, timeout=10)
        check("PUT on an unknown id is 404", r.status_code == 404)

        r = s.post(f"{base}/api/crons/{cid}/run", timeout=10)
        body = r.json()
        check("Run now answers ok with the assistant chat",
              r.status_code == 200 and body.get("ok") is True
              and isinstance(body.get("chat_id"), int), f"{body}")
        ev = s.get(f"{base}/api/chats/{body['chat_id']}/events",
                   timeout=10).json()
        evs = ev["events"] if isinstance(ev, dict) else ev
        echo = [e for e in evs if e.get("type") == "user_message"
                and (e.get("payload") or {}).get("text") == "route ping"]
        check("the run echoes into the assistant chat as engine work",
              len(echo) == 1
              and echo[0]["payload"].get("source") == "engine"
              and echo[0]["payload"].get("label") == "Scheduled task",
              f"n={len(echo)}")
        # gh #69: Run now records a manual history row that the
        # watcher closes once the turn lands (no LLM -> error).
        runs = {"items": []}
        deadline = time.time() + 4
        while time.time() < deadline:
            runs = s.get(f"{base}/api/crons/{cid}/runs", timeout=10).json()
            if runs.get("items") and runs["items"][0]["status"] != "running":
                break
            time.sleep(0.2)
        first = (runs.get("items") or [{}])[0]
        # gh #90: a Run-now turn whose model endpoint is down closes
        # 'unreachable' (not 'error') — still a closed row, so it
        # belongs in the set of terminal statuses here.
        check("Run now records a manual history row that closes",
              len(runs.get("items", [])) >= 1
              and first.get("triggered_by") == "manual"
              and first.get("status") in ("ok", "error", "silent",
                                          "unreachable")
              and first.get("finished_at") is not None, f"runs={runs}")

        r = s.delete(f"{base}/api/crons/{cid}", timeout=10)
        r2 = s.put(f"{base}/api/crons/{cid}", json={"active": True},
                   timeout=10)
        check("delete then PUT is 404",
              r.status_code == 200 and r2.status_code == 404)
    finally:
        srv.terminate()
        srv.wait(timeout=10)


def scheduler_part():
    import requests
    port = 8552
    _free(port)
    base = f"http://127.0.0.1:{port}"
    srv = start_server(port, f"/tmp/tb_cronaudit_s_{os.getpid()}.db",
                       True)
    try:
        wait_up(base)
        s = requests.Session()
        login(s, base, f"cs_{int(time.time())}@x.io")
        cid = s.post(f"{base}/api/crons",
                     json={"prompt": "SCHED75 fire", "cron": "2"},
                     timeout=10).json()["id"]
        chat = None
        evs = []
        t0 = time.time()
        while time.time() - t0 < 20:
            rows = s.get(f"{base}/api/crons", timeout=10).json()
            c = [x for x in rows if x["id"] == cid][0]
            chats = s.get(f"{base}/api/chats?include_internal=1", timeout=10).json()
            chats = chats["chats"] if isinstance(chats, dict) else chats
            ach = next((ch for ch in chats
                        if ch.get("internal") and ch.get("title") == "Scheduled tasks"), None)
            if ach:
                chat = ach["id"]
                ev = s.get(f"{base}/api/chats/{chat}/events",
                           timeout=10).json()
                evs = ev["events"] if isinstance(ev, dict) else ev
                if any((e.get("payload") or {}).get("text") ==
                       "SCHED75 fire" for e in evs):
                    break
            time.sleep(0.5)
        fired = any((e.get("payload") or {}).get("text") ==
                    "SCHED75 fire" and e.get("type") == "user_message"
                    and (e.get("payload") or {}).get("source")
                    == "engine" for e in evs)
        vis_chats = s.get(f"{base}/api/chats", timeout=10).json()
        vis_chats = vis_chats["chats"] if isinstance(vis_chats, dict) else vis_chats
        hidden_from_default = all(not ch.get("internal") for ch in vis_chats)
        rows = s.get(f"{base}/api/crons", timeout=10).json()
        c = [x for x in rows if x["id"] == cid][0]
        check("scheduler fires the due cron into the invisible internal channel (#38)",
              fired and hidden_from_default, f"events={len(evs)} hidden={hidden_from_default}")
        runs = s.get(f"{base}/api/crons/{cid}/runs", timeout=10).json()
        check("a scheduler fire records its own history row (gh #69)",
              any(r.get("triggered_by") == "scheduler"
                  for r in runs.get("items", [])), f"runs={runs}")
        check("after firing, next_run is back in the future",
              c["next_run"] > time.time() - 3, f"next_run={c['next_run']}")
    finally:
        srv.terminate()
        srv.wait(timeout=10)


def ui_part():
    """gh #69 in the browser: Settings shows each cron's run rows.

    Expected values are read off the server (GET runs) and
    compared to the disclosure text - measured == expected, with
    the unfired second cron as the control. Captures land at
    /tmp/tb69_runs_desktop.png and /tmp/tb69_runs_mobile.png.
    """
    import requests
    from playwright.sync_api import sync_playwright

    port = int(os.environ.get("TB_UI_PORT", "8561"))
    _free(port)
    base = f"http://127.0.0.1:{port}"
    db = f"/tmp/tb_cronui_{os.getpid()}.db"
    srv = start_server(port, db, False)
    pr = None
    try:
        wait_up(base)
        s = requests.Session()
        r = s.post(f"{base}/api/register",
                   json={"email": f"c69ui{int(time.time())}@x.io",
                         "password": "pass-123"}, timeout=10)
        assert r.status_code == 201, r.text
        _with_model(s, base)
        cookie = s.cookies.get("tb_session")
        cid = s.post(f"{base}/api/crons", timeout=10,
                     json={"prompt": "69UI run", "cron": "3600",
                           "active": True}).json()["id"]
        s.post(f"{base}/api/crons/{cid}/run", timeout=10)
        first = {}
        deadline = time.time() + 5
        while time.time() < deadline:
            items = s.get(f"{base}/api/crons/{cid}/runs",
                          timeout=10).json().get("items", [])
            if items and items[0]["status"] != "running":
                first = items[0]
                break
            time.sleep(0.2)

        pr = sync_playwright().start()
        b = pr.chromium.launch()
        pg = b.new_context(bypass_csp=True, viewport={"width": 1280,
                                     "height": 900}).new_page()
        pg.goto(base, wait_until="domcontentloaded")
        pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                    cookie)
        pg.goto(base, wait_until="networkidle")
        pg.evaluate("() => nav('settings')")
        pg.wait_for_selector(".cron-row", timeout=8000)
        row = pg.locator(".cron-row", has_text="69UI run").first
        disc = row.locator("xpath=following-sibling::details[1]")
        disc.locator("summary").click()
        pg.wait_for_selector(".cron-history__row", timeout=5000)
        text = disc.locator(".cron-history__row").first.inner_text()
        want = f"{first.get('status')} · {first.get('triggered_by')} ·"
        check("disclosure lists the run row exactly as the API holds it",
              text.startswith(want), f"text={text!r} want={want!r}")
        pg.screenshot(path="/tmp/tb69_runs_desktop.png")

        pg2 = b.new_context(bypass_csp=True, viewport={"width": 390,
                                      "height": 844}).new_page()
        pg2.goto(base, wait_until="domcontentloaded")
        pg2.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                     cookie)
        pg2.goto(base, wait_until="networkidle")
        pg2.evaluate("() => nav('settings')")
        pg2.wait_for_selector(".cron-row", timeout=8000)
        row2 = pg2.locator(".cron-row", has_text="69UI run").first
        disc2 = row2.locator("xpath=following-sibling::details[1]")
        disc2.locator("summary").click()
        pg2.wait_for_selector(".cron-history__row", timeout=5000)
        box = disc2.bounding_box()
        check("mobile: the disclosure fits inside 390 px",
              box is not None and box["x"] >= 0
              and box["x"] + box["width"] <= 390, f"box={box}")
        s.post(f"{base}/api/crons", timeout=10,
                      json={"prompt": "69UI never", "cron": "7200",
                            "active": True}).json()["id"]
        pg2.reload(wait_until="networkidle")
        pg2.evaluate("() => nav('settings')")
        pg2.wait_for_selector(".cron-row", timeout=8000)
        row3 = pg2.locator(".cron-row", has_text="69UI never").first
        disc3 = row3.locator("xpath=following-sibling::details[1]")
        disc3.locator("summary").click()
        pg2.wait_for_selector(".cron-history__empty", timeout=5000)
        check("control: an unfired cron's disclosure says 'No runs yet.'",
              disc3.locator(".cron-history__empty").inner_text()
              == "No runs yet.")
        pg2.screenshot(path="/tmp/tb69_runs_mobile.png")
        b.close()
    finally:
        if pr is not None:
            pr.stop()
        srv.terminate()
        srv.wait(timeout=10)


def main():
    store_part()
    loop_part()
    routes_part()
    scheduler_part()
    ui_part()
    bad = results.count(False)
    print(f"cron audit: {len(results) - bad}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
