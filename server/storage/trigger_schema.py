"""Event sources, delivery and queue indexes for the store bootstrap."""

TRIGGER_SCHEMA = """
            CREATE TABLE IF NOT EXISTS triggers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                prompt TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                cap_hash BLOB NOT NULL,
                UNIQUE(user_id, id)
            );
            CREATE TABLE IF NOT EXISTS event_hooks (
                trigger_id INTEGER PRIMARY KEY REFERENCES triggers(id) ON DELETE CASCADE,
                signing_key TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trigger_events (
                run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                trigger_id INTEGER NOT NULL,
                event_hash BLOB NOT NULL,
                body_hash BLOB NOT NULL,
                received INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                prompt TEXT, payload TEXT,
                FOREIGN KEY(user_id, trigger_id) REFERENCES triggers(user_id, id) ON DELETE CASCADE,
                UNIQUE(trigger_id, event_hash)
            );
            CREATE TABLE IF NOT EXISTS trigger_intake (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                received INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS trigger_arrivals ON trigger_intake(user_id, received);
            CREATE INDEX IF NOT EXISTS trigger_queue ON trigger_events(user_id, status, run_id);
            CREATE UNIQUE INDEX IF NOT EXISTS trigger_running ON trigger_events(user_id)
                WHERE status='running';
            CREATE TABLE IF NOT EXISTS event_listeners (
                trigger_id INTEGER PRIMARY KEY REFERENCES triggers(id) ON DELETE CASCADE,
                mode TEXT NOT NULL, url TEXT NOT NULL, interval INTEGER,
                failures INTEGER NOT NULL DEFAULT 0, retry_at INTEGER NOT NULL DEFAULT 0,
                rejected INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS listener_log (
                trigger_id INTEGER NOT NULL REFERENCES triggers(id) ON DELETE CASCADE,
                state TEXT NOT NULL, recorded_at INTEGER NOT NULL
            );
""".strip("\n")
