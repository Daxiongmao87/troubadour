"""Fixture-backed verification of the nightly Feed and follow-up paths."""
import json
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server.db import Store, _FEED_SCHEMA
from server import feed_posts, interests, onboarding, pypi_watch, steam_watch
from server.bus import Hub
from server.engine import Engine


def test_nightly_posts_followups():
    """Exercise stored and delivered outcomes against deterministic replies."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / 'test.db'
        store = Store(path)
        uid = store.create_user('first@example.test', 'password123')
        other = store.create_user('other@example.test', 'password123')
        # A pre-post database also predates the discovery queue.
        store._conn.execute('DROP TABLE feed_notice_items')
        store._conn.execute('DROP TABLE feed_items')
        store._conn.execute(_FEED_SCHEMA.replace(",'post'", ''))
        old = store.feed_add(uid, 'needs_you', 'Approval', '', ref_id=77)
        store = Store(path)
        assert store.feed_list(uid)[0] == old
        store.feed_prompt_put(uid, 'Hiking news, concise')
        chat = store.assistant_chat(uid)
        event = store.events_append(chat, 'user_message', {'text': 'My hike is on Tuesday'})
        store.events_append(chat, 'user_message', {'text': 'nightly only', 'source': 'engine'})
        store.events_append(store.assistant_chat(other), 'user_message', {'text': 'private'})
        now = int(time.time()) + 3 * 86400
        settings = store.settings_get(uid)
        with patch.object(interests.client, 'chat', return_value={'content': json.dumps([
            {'topic': 'Tuesday hike', 'kind': 'open_question', 'strength': 'strong', 'evidence': [0]},
            {'topic': 'Bad evidence', 'kind': 'interest', 'evidence': [99]},
        ])}) as complete:
            interests.distill(store, uid, settings, now)
            assert 'nightly only' not in str(complete.call_args)
            assert 'private' not in str(complete.call_args)
        record, = store.interest_list(uid, now)
        assert record['evidence'][0]['seq'] == event['seq']
        assert not store.interest_list(other, now)
        # the Feed writes researched posts: a search is configured and the
        # card cites the item it was shown
        import sys as _sys
        from pathlib import Path as _P
        _sys.path.insert(0, str(_P(__file__).resolve().parent))
        from _feedkit import research_on
        item = research_on(feed_posts.config, feed_posts.research, store, uid, topic='hiking trails')
        with patch.object(feed_posts.client, 'chat', return_value={'content': json.dumps([
            {'title': 'Trail reopens', 'body': 'The ridge trail reopened.', 'source_url': item}
        ])}) as complete:
            feed_posts.generate(store, uid, settings)
            feed_posts.generate(store, uid, settings)
            assert 'Hiking news, concise' in str(complete.call_args)
            assert 'Tuesday hike' in str(complete.call_args)
        posts = [row for row in store.feed_list(uid) if row['kind'] == 'post']
        # gh #61 moved "this card proposes work" off ref_id and onto its own
        # column. The pin here asserted the overload (`ref_id == 1`), which is
        # the approval-id namespace: a post row must never carry one. The seed
        # card is included because #61's backfill erases that overload from
        # upgraded accounts (`SET actionable = 1, ref_id = NULL WHERE kind =
        # 'post' AND ref_id = 1`), so a fresh seed must not re-create what the
        # migration deletes: one state for one logical row, not one per
        # install path.
        # The account had no feed, so the pass filed the onboarding set
        # (server/onboarding.py, oldest-first here) once, then the one
        # researched card; the second pass found nothing new and wrote nothing.
        seeded = [bool(a) for _t, _b, a in reversed(onboarding.CARDS)]
        assert len(posts) == len(seeded) + 1, posts
        assert [row['ref_id'] for row in posts] == [None] * len(posts), posts
        assert [bool(row['actionable']) for row in posts] == seeded + [False], posts
        assert posts[-1]['title'] == 'Trail reopens', posts
        rows_expected = len(posts) + 1   # the posts plus the old approval row
        engine = Engine(store, manager=None, hub=Hub())
        with patch.object(interests.client, 'chat', return_value={'content': json.dumps({
            'id': record['id'], 'text': 'You mentioned your Tuesday hike. How did it go?'
        })}) as complete:
            interests.check_in(store, engine, uid, settings, now)
            complete.assert_not_called()
            store.settings_put(uid, {'proactive': 'all'})
            settings = store.settings_get(uid)
            interests.check_in(store, engine, uid, settings, now)
            interests.check_in(store, engine, uid, settings, now)
            assert complete.call_count == 1
        assert store.follow_up_sent(chat, record['id'])
        assert len(store.feed_list(uid)) == rows_expected
        assert not store.interest_retire(other, record['id'])
        assert store.interest_retire(uid, record['id'])
        # only the topic the test stated for the Feed's research is left
        assert [r['topic'] for r in Store(path).interest_list(uid, now)] == ['hiking trails']
        store.interest_record(uid, 'Portal 2', 'watch', 'active', record['evidence'], now, 'steam')
        search = Mock(status_code=200)
        search.json.return_value = {"items": [{"id": 620, "name": "Portal 2"}]}
        app = Mock(status_code=200)
        app.json.return_value = {"620": {"success": True, "data": {
            "type": "game", "name": "Portal 2", "steam_appid": 620,
            "price_overview": {"initial": 999, "final": 499, "discount_percent": 50},
        }}}
        store.settings_put(uid, {"proactive": "off"})
        with patch.object(steam_watch.requests, "get") as fetch:
            interests.check_external(store, engine, uid, store.settings_get(uid), now)
            fetch.assert_not_called()
        store.settings_put(uid, {"proactive": "only-important"})
        with patch.object(steam_watch.requests, "get", side_effect=[search, app]) as fetch:
            with patch.object(interests.client, "chat", return_value={"content": "yes"}):
                interests.check_external(store, engine, uid, store.settings_get(uid), now)
                interests.check_external(store, engine, uid, store.settings_get(uid), now)
            assert fetch.call_count == 2
        # #16 changes the delivery contract: a grounded sale is now a
        # sourced Feed discovery with a queued digest, not its own chat ping.
        rows = store.feed_list(uid)
        assert "50% off" in rows[-1]["title"] and len(rows) == rows_expected + 1
        assert "50% off" not in str(store.events_after(chat)[-1]["payload"])
        assert not any("50% off" in item["title"] for item in store.feed_since(uid, 0))
        print("PASS migration, scoping, authored posts, ledger, gated check-in and Steam sale")


def test_pypi_release_since():
    """Only a newer public release with a non-yanked file counts."""
    response = Mock(status_code=200)
    response.json.return_value = {"info": {"version": "2.1.0"}, "urls": [
        {"upload_time_iso_8601": "2026-11-18T11:00:00Z", "yanked": False},
        {"upload_time_iso_8601": "2026-11-18T12:00:00Z", "yanked": False},
    ]}
    with patch.object(pypi_watch.requests, "get", return_value=response) as fetch:
        assert pypi_watch.release_since("../other", 0, 1) is None
        fetch.assert_not_called()
        release = pypi_watch.release_since("example-project", 0, 1)
        assert release["version"] == "2.1.0"
        assert pypi_watch.release_since("example-project", 2_000_000_000, 1) is None
        for item in response.json.return_value["urls"]:
            item["yanked"] = True
        assert pypi_watch.release_since("example-project", 0, 1) is None


if __name__ == "__main__":
    test_nightly_posts_followups()
    test_pypi_release_since()
