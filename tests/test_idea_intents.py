"""gh #69: "Never" is an intent, not amnesia.

Dismiss ("Never") was a DELETE: the user's negative preference reached
the API and evaporated, while `state='accepted'` was written and never
read — the same write-only-column anti-pattern flagged for feed's
`seen_at` in gh #61. This suite pins the contract that fixes it:

  store       server/db.py: set_state accepts 'dismissed'; idea_list
              hides dismissed rows; idea_dismissals() exposes them to
              consumers; hard delete still erases for good.
  suppression server/suppression.py: ONE matcher (casefolded topic
              substring) shared by both nightly consumers.
  consumers   interests.distill drops a candidate whose topic was
              dismissed; feed_posts.generate receives the never-list
              in its context AND refuses a generated card that
              mentions one (the deterministic half of the seam).

The data layer runs on the real Store, the two consumer seams on
scripted fakes, and the UI half on a real server with Chromium:
Dismiss (Never) must remove the card, stay gone across a reload, and
leave the row behind with state='dismissed' — recorded, not amnesia.
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

results = []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f" [{extra}]" if extra else ""))


def store_part():
    from server.db import Store, StoreError
    db = f"/tmp/tb_ideaintents_{os.getpid()}.db"
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(db + suffix)
        except FileNotFoundError:
            pass
    st = Store(db)
    uid = st.create_user("ii@x.io", "pass-123")
    other = st.create_user("ii2@x.io", "pass-123")

    gone = st.idea_add(uid, "Trail running race", "june 5k", source="agent")
    snooze = st.idea_add(uid, "Sourdough class")
    keep = st.idea_add(uid, "Fix the bike brake")
    accept = st.idea_add(uid, "Renew passport")

    try:
        st.set_state(uid, gone, "dismissed")
        ok, why = True, ""
    except StoreError as exc:
        ok, why = False, str(exc)
    check("set_state records 'dismissed' instead of refusing", ok, why)

    st.set_state(uid, snooze, "snoozed")
    st.set_state(uid, accept, "accepted")
    ids = {row["id"] for row in st.idea_list(uid)}
    check("idea_list hides the dismissed row", gone not in ids, f"ids={ids}")
    check("idea_list still carries open/snoozed/accepted",
          {snooze, accept, keep} <= ids, f"ids={ids}")
    stashed = {row["id"]: row for row in st.idea_list(uid)}
    check("accepted is a readable state, not write-only",
          stashed.get(accept, {}).get("state") == "accepted")

    try:
        rows = st.idea_dismissals(uid)
    except AttributeError:
        rows = None
    check("idea_dismissals returns the dismissed row with its topic",
          rows is not None and len(rows) == 1 and rows[0]["id"] == gone
          and rows[0]["title"] == "Trail running race", f"rows={rows}")
    try:
        isolated = st.idea_dismissals(other) == []
    except AttributeError:
        isolated = False
    check("idea_dismissals is per-account", isolated)

    try:
        st.set_state(uid, gone, "bogus")
        refused = False
    except StoreError:
        refused = True
    check("bogus states are still refused", refused)

    st.idea_delete(uid, gone)
    try:
        erased = st.idea_dismissals(uid) == []
    except AttributeError:
        erased = False
    check("hard delete erases a dismissed row for good", erased)


class FakeStore:
    """Only the seams interests.distill / feed_posts.generate call."""

    def __init__(self, dismissed):
        self.dismissed = dismissed
        self.messages = [{"chat_id": 1, "seq": 1, "created_at": 1,
                          "text": "I keep thinking about new boots"}]
        self.recorded = []
        self.added = []

    def recent_user_messages(self, user_id, limit=30):
        return self.messages

    def interest_record(self, user_id, topic, kind, state, evidence, now,
                        source=""):
        self.recorded.append(topic)

    def idea_dismissals(self, user_id):
        return self.dismissed
    def memory_read(self, user_id, name):
        # gh #67: the seams consult the consent file's Never section
        # (suppression.never_list, feed_posts.generate); this fake
        # keeps no consent text, so refusals come from dismissals
        # alone - prefs_never("") is the empty section.
        return ""

    def feed_list(self, user_id, after_id=0, limit=None, before_id=None, **kw):
        return [{"id": 1, "kind": "post", "title": "seed card", "body": ""}]

    def feed_source_urls(self, user_id, limit=300):
        return set()

    def feed_prompt_get(self, user_id):
        return "be concise"

    def idea_list(self, user_id):
        return []

    def goal_list(self, user_id):
        return []

    # gh #61 G2 moved feed_posts.generate's context: it now reads
    # the hearted titles too. The fake grows with the production
    # seam, not the assertion -- no expectation changes here.
    def feed_liked_titles(self, user_id):
        return []

    # Feed reports join the never list (server/suppression.py) and the
    # nightly writer seeds the onboarding set once per account; the fake
    # grows with those production seams, not the assertions.
    def feed_reported_titles(self, user_id, limit=20):
        return []

    def feed_has_post(self, user_id):
        return True

    # distill now shows the model what was removed (interests.distill)
    def interest_retired_topics(self, user_id, limit=20):
        return []

    def interest_list(self, user_id, now):
        # one topic the owner stated, so the Feed has something to research
        return [{"id": 9, "topic": "astronomy", "kind": "interest", "state": "active",
                 "source": "owner", "created_at": 1, "evidence": []}]

    def paused(self, user_id):
        return False

    def feed_add(self, user_id, kind, title, body, **kw):
        self.added.append(title)
        return {"id": len(self.added)}


def suppression_parts():
    from agentcore import client
    from server import feed_posts, interests, suppression

    check("suppression.hits is a casefolded topic match",
          suppression.hits("Best HIKING boots for you", ["hiking"])
          and not suppression.hits("Night sky photography", ["hiking"]))

    never = [{"id": 1, "title": "Hiking", "body": "", "source": "agent"}]

    # distill seam: the model proposes a dismissed topic and a clean one.
    fake = FakeStore(never)
    real_chat = client.chat

    def distill_chat(settings, messages, **kw):
        return {"content": json.dumps([
            {"topic": "Hiking boots", "kind": "interest",
             "strength": "strong", "evidence": [0]},
            {"topic": "Model trains", "kind": "interest",
             "strength": "strong", "evidence": [0]},
        ])}

    client.chat = distill_chat
    try:
        interests.distill(fake, 1, {}, 1)
    finally:
        client.chat = real_chat
    check("distill drops a candidate on a Never'd topic",
          fake.recorded == ["Model trains"], f"recorded={fake.recorded}")

    # generate seam: the context carries the list, and a card that
    # mentions a dismissed topic is refused even though the model wrote it.
    fake2 = FakeStore(never)
    seen = {}

    item = "https://news.example/sky"

    def generate_chat(settings, messages, **kw):
        seen["user"] = messages[-1]["content"]
        return {"content": json.dumps([
            {"title": "Night sky photography", "body": "clear skies this week",
             "source_url": item},
            {"title": "Best hiking boots", "body": "for the trails",
             "source_url": item},
        ])}

    from server import config, research
    saved = (config.SEARCH, config.SEARCH_URL, research.search, research.fetch_excerpt)
    config.SEARCH, config.SEARCH_URL = "ddgs", "http://search.invalid"
    research.search = lambda q, limit=6: [{"title": "Sky", "url": item,
                                           "snippet": "clear skies", "published": ""}]
    research.fetch_excerpt = lambda u: {"title": "Sky", "text": "clear skies. " + "The forecast holds dry and bright for the week ahead. " * 9, "image": ""}
    client.chat = generate_chat
    try:
        feed_posts.generate(fake2, 1, {})
    finally:
        client.chat = real_chat
        config.SEARCH, config.SEARCH_URL, research.search, research.fetch_excerpt = saved
    check("generate context carries the Never list",
          "Hiking" in seen.get("user", ""),
          f"user={str(seen.get('user', ''))[:80]}")
    check("generate refuses a card that mentions a Never'd topic",
          fake2.added == ["Night sky photography"], f"added={fake2.added}")


def ui_part():
    """gh #69 in the browser: Dismiss (Never) records, not amnesia.

    The card vanishes on click, stays gone across a reload (the
    server hides dismissed rows), and the row SURVIVES with
    state='dismissed' — that row is the suppression input the
    nightly consumers read. The snoozed card still painting after
    the reload is the control proving the absence checks are not
    vacuous; an accepted idea never paints — Do graduates it.
    """
    import socket
    import sqlite3
    import subprocess

    import requests
    from _boot import wait_up
    from playwright.sync_api import sync_playwright

    from server.db import Store

    port = int(os.environ.get("TB_PORT", "8551"))
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            raise RuntimeError(f"port {port} busy; rerun with TB_PORT=…")
    base = f"http://127.0.0.1:{port}"
    db = f"/tmp/tb_ideaui_{os.getpid()}.db"
    run_root = f"/tmp/tb_ideaui_sb_{os.getpid()}"
    email = f"i69_{os.getpid()}@x.io"
    os.makedirs(run_root, exist_ok=True)
    srv = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app",
         "--port", str(port), "--log-level", "warning"],
        cwd=ROOT, env=dict(os.environ, TROUBADOUR_DB_PATH=db,
                           TROUBADOUR_SANDBOX_ROOT=run_root,
                           TROUBADOUR_SANDBOX_MODE="elastic",
                           TROUBADOUR_CRON_ENABLED="false",
                           TROUBADOUR_NIGHTLY_ENABLED="false"))
    pr = None
    try:
        wait_up(base)
        s = requests.Session()
        r = s.post(f"{base}/api/register",
                   json={"email": email, "password": "pass-123"},
                   timeout=10)
        assert r.status_code == 201, r.text
        cookie = s.cookies.get("tb_session")
        con = sqlite3.connect(db)
        uid = con.execute("SELECT id FROM users WHERE email = ?",
                          (email,)).fetchone()[0]
        con.close()
        st = Store(db)
        gone = st.idea_add(uid, "69 Race day plan", "park loop",
                           source="agent")
        sn = st.idea_add(uid, "69 Snoozed thing", source="agent")
        st.set_state(uid, sn, "snoozed")
        acc = st.idea_add(uid, "69 Accepted thing", source="agent")
        st.set_state(uid, acc, "accepted")

        pr = sync_playwright().start()
        b = pr.chromium.launch()
        pg = b.new_context(bypass_csp=True, viewport={"width": 1280,
                                     "height": 900}).new_page()
        pg.goto(base, wait_until="domcontentloaded")
        pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                    cookie)
        pg.goto(base, wait_until="networkidle")
        pg.locator(".tab[data-tab=ideas]").click()
        pg.wait_for_selector(".card:has-text('69 Snoozed thing')",
                             timeout=8000)
        check("suggestions and snoozed both paint (control)",
              pg.locator(".card:has-text('69 Race day plan')").count() == 1)
        check("accepted ideas never paint in the working grids",
              pg.locator(".card:has-text('69 Accepted thing')").count() == 0)

        card = pg.locator(".card:has-text('69 Race day plan')").first
        card.locator("button[data-action=dismiss]").click()
        pg.wait_for_timeout(400)
        check("Dismiss (Never) removes the card on click",
              pg.locator(".card:has-text('69 Race day plan')").count() == 0)

        pg.reload(wait_until="networkidle")
        pg.locator(".tab[data-tab=ideas]").click()
        pg.wait_for_selector(".card:has-text('69 Snoozed thing')",
                             timeout=8000)
        check("the dismissed idea stays gone after a reload",
              pg.locator(".card:has-text('69 Race day plan')").count() == 0)

        con = sqlite3.connect(db)
        row = con.execute("SELECT state FROM ideas WHERE id = ?",
                          (gone,)).fetchone()
        con.close()
        check("the row survives as state='dismissed' (recorded, not amnesia)",
              row is not None and row[0] == "dismissed", f"row={row}")
        check("idea_dismissals exposes the row to the consumers",
              [w["id"] for w in st.idea_dismissals(uid)] == [gone])
        # gh #69 part C: graduation makes a real object and records
        # the promotion as state + link on the idea row.
        gid = s.post(f"{base}/api/ideas", timeout=10,
                     json={"title": "69 weekly weigh-in"}).json()["id"]
        gr = s.post(f"{base}/api/ideas/{gid}/graduate", timeout=10,
                    json={"kind": "cron", "every": "1800"})
        made = [x for x in s.get(f"{base}/api/crons", timeout=10).json()
                if x["id"] == gr.json().get("id")] \
            if gr.status_code == 200 else []
        check("graduating to cron creates the schedule",
              gr.status_code == 200 and len(made) == 1
              and "69 weekly weigh-in" in made[0]["prompt"]
              and made[0]["cron"] == "1800", f"gr={gr.text[:90]}")
        con = sqlite3.connect(db)
        link = con.execute("SELECT state, link_kind, link_id FROM ideas "
                           "WHERE id = ?", (gid,)).fetchone()
        con.close()
        check("the promotion is recorded: accepted plus cron link",
              link[0] == "accepted" and link[1] == "cron"
              and link[2] == gr.json().get("id"), f"link={link}")
        check("the API row keeps its promotion: accepted plus link",
              any(x["id"] == gid and x["state"] == "accepted"
                  and x["link_kind"] == "cron"
                  and x["link_id"] == gr.json().get("id") for x in
                  s.get(f"{base}/api/ideas", timeout=10).json()))
        gid2 = s.post(f"{base}/api/ideas", timeout=10,
                      json={"title": "69 learn piano"}).json()["id"]
        g2 = s.post(f"{base}/api/ideas/{gid2}/graduate", timeout=10,
                    json={"kind": "goal"})
        check("graduating to goal creates the goal",
              g2.status_code == 200 and any(
                  x["id"] == g2.json().get("id") for x in
                  s.get(f"{base}/api/goals", timeout=10).json()),
              f"g2={g2.text[:90]}")
        gid3 = s.post(f"{base}/api/ideas", timeout=10,
                      json={"title": "69 watch prices"}).json()["id"]
        g3 = s.post(f"{base}/api/ideas/{gid3}/graduate", timeout=10,
                    json={"kind": "watch", "url": "https://x.test/page"})
        check("graduating to watch tracks the https page",
              g3.status_code == 200 and any(
                  x.get("kind") == "watch"
                  and x.get("source") == "https://x.test/page"
                  and x.get("topic") == "69 watch prices" for x in
                  s.get(f"{base}/api/interests", timeout=10).json()),
              f"g3={g3.text[:90]}")
        gid4 = s.post(f"{base}/api/ideas", timeout=10,
                      json={"title": "69 just talk"}).json()["id"]
        g4 = s.post(f"{base}/api/ideas/{gid4}/graduate", timeout=10,
                    json={"kind": "chat"})
        check("chat graduation records accepted with no object",
              g4.status_code == 200 and g4.json().get("id") is None,
              f"g4={g4.text[:90]}")
        bad1 = s.post(f"{base}/api/ideas/{gid4}/graduate", timeout=10,
                      json={"kind": "spaceship"})
        bad2 = s.post(f"{base}/api/ideas/999999/graduate", timeout=10,
                      json={"kind": "chat"})
        bad3 = s.post(f"{base}/api/ideas", timeout=10,
                      json={"title": "69 no url"}).json()["id"]
        bad3r = s.post(f"{base}/api/ideas/{bad3}/graduate", timeout=10,
                       json={"kind": "watch", "url": "http://x.test"})
        bad4 = s.post(f"{base}/api/ideas", timeout=10,
                      json={"title": "69 bad cadence"}).json()["id"]
        bad4r = s.post(f"{base}/api/ideas/{bad4}/graduate", timeout=10,
                       json={"kind": "cron", "every": "nonsense"})
        check("bad kind 400, unknown idea 404, non-https watch 400, "
              "bad cadence 400",
              bad1.status_code == 400 and bad2.status_code == 404
              and bad3r.status_code == 400 and bad4r.status_code == 400,
              f"{bad1.status_code}/{bad2.status_code}/"
              f"{bad3r.status_code}/{bad4r.status_code}")

        # gh #69 part C in the browser: Do now asks what will exist,
        # states it, then builds that object — not a composer string.
        st.idea_add(uid, "69 spec target", body="monthly stats",
                    source="agent")
        pg.reload(wait_until="networkidle")
        pg.locator(".tab[data-tab=ideas]").click()
        pg.wait_for_selector(".card:has-text('69 spec target')",
                             timeout=8000)
        pg.locator(".card:has-text('69 spec target') button",
                   has_text="Do").first.click()
        pg.wait_for_selector(".modal__card", timeout=4000)
        note = pg.locator(".field__note").first.inner_text()
        check("the modal says what each kind creates",
              "main chat" in note and "Goals" in note, f"note={note[:80]}")
        pg.screenshot(path="/tmp/tb69_spec_modal.png")
        pg.select_option(".modal__card select", "cron")
        pg.locator(".modal__card .field:has-text('Every') input").fill(
            "3600")
        pg.locator(".modal__card .btn--primary").click()
        # The server can commit the schedule before the browser receives
        # the response and removes the card.
        target = pg.locator(".card:has-text('69 spec target')")
        target.wait_for(state="detached")
        crons2 = s.get(f"{base}/api/crons", timeout=10).json()
        check("confirming builds the schedule and clears the card",
              target.count() == 0
              and any("69 spec target" in c["prompt"] for c in crons2),
              f"crons={[c['prompt'][:24] for c in crons2][:4]}")
    finally:
        if pr is not None:
            pr.stop()
        srv.terminate()
        srv.wait(timeout=10)


def main():
    store_part()
    suppression_parts()
    ui_part()
    ok = sum(results)
    print(f"idea intents: {ok}/{len(results)} passed")
    return 1 if ok != len(results) else 0


if __name__ == "__main__":
    sys.exit(main())
