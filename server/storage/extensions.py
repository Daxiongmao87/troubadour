"""Account-owned inert packages. Staging has no activation or approval side effects."""
from agentcore.extension_sdk import PackageError, inspect_package

from .. import config
from .base import _rolls_back


EXTENSION_SCHEMA = """
CREATE TABLE IF NOT EXISTS extension_control (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    safe INTEGER NOT NULL,
    generation INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS extension_packages (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    digest TEXT NOT NULL,
    data BLOB NOT NULL,
    PRIMARY KEY(user_id, name, version),
    UNIQUE(user_id, digest)
);
CREATE TABLE IF NOT EXISTS extension_previously_enabled (
    user_id INTEGER NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY(user_id, digest),
    FOREIGN KEY(user_id, digest) REFERENCES extension_packages(user_id, digest) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS extension_grants (
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY(user_id, name),
    FOREIGN KEY(user_id, digest) REFERENCES extension_packages(user_id, digest) ON DELETE CASCADE
);
"""


class ExtensionsMixin:
    @_rolls_back
    def extension_import(self, user_id, data):
        if config.EXTENSIONS_DISABLED or self.extension_state(user_id)[0]:
            raise PackageError("EXTENSIONS_SUSPENDED")
        meta = inspect_package(data)
        self._conn.execute(
            "INSERT INTO extension_packages(user_id, name, version, digest, data) VALUES(?,?,?,?,?) "
            "ON CONFLICT(user_id, name, version) DO NOTHING",
            (user_id, meta["id"], meta["version"], meta["digest"], data))
        if self.extension_export(user_id, meta["digest"]) != data:
            raise PackageError("Version already staged with different content")
        self._conn.commit()
        return meta

    def extension_export(self, user_id, digest):
        row = self._conn.execute(
            "SELECT data FROM extension_packages WHERE user_id=? AND digest=?", (user_id, digest)
        ).fetchone()
        if row is None:
            return None
        if inspect_package(row["data"])["digest"] != digest:
            raise PackageError("Stored package digest mismatch")
        return row["data"]

    def extension_versions(self, user_id):
        rows = self._conn.execute(
            "SELECT data, digest FROM extension_packages WHERE user_id=? ORDER BY name, version",
            (user_id,))
        versions = []
        for row in rows:
            meta = inspect_package(row["data"])
            if meta["digest"] != row["digest"]:
                raise PackageError("Stored package digest mismatch")
            versions.append(meta)
        return versions

    def extension_state(self, user_id):
        row = self._conn.execute(
            "SELECT safe, generation FROM extension_control WHERE user_id=?", (user_id,)
        ).fetchone()
        return (bool(row["safe"]), row["generation"]) if row else (False, 0)

    @_rolls_back
    def extension_set_safe(self, user_id, enabled):
        self._conn.execute(
            "INSERT INTO extension_control(user_id, safe, generation) VALUES(?,?,1) "
            "ON CONFLICT(user_id) DO UPDATE SET safe=excluded.safe, generation=generation+1 "
            "WHERE excluded.safe = 1 OR safe != excluded.safe", (user_id, int(enabled)))
        self._conn.commit()

    def extension_was_enabled(self, user_id, digest):
        return self._conn.execute(
            "SELECT 1 FROM extension_previously_enabled WHERE user_id=? AND digest=?",
            (user_id, digest)).fetchone() is not None

    def extension_grants(self, user_id):
        return {r["digest"] for r in self._conn.execute(
            "SELECT digest FROM extension_grants WHERE user_id=?", (user_id,))}

    @_rolls_back
    def extension_grant(self, user_id, digest, enabled, expected):
        conn = self._conn
        if (config.EXTENSIONS_DISABLED or self.extension_state(user_id) != (False, expected)):
            conn.rollback()
            return False
        conn.execute(
            "INSERT OR IGNORE INTO extension_previously_enabled SELECT user_id,digest "
            "FROM extension_grants WHERE user_id=?", (user_id,))
        if enabled:
            changed = conn.execute(
                "INSERT INTO extension_grants(user_id,name,digest) "
                "SELECT user_id,name,digest FROM extension_packages WHERE user_id=? AND digest=? "
                "ON CONFLICT(user_id,name) DO UPDATE SET digest=excluded.digest",
                (user_id, digest)).rowcount
        else:
            changed = conn.execute(
                "DELETE FROM extension_grants WHERE user_id=? AND digest=?", (user_id, digest)).rowcount
        if not changed:
            conn.rollback()
            return False
        conn.execute(
            "INSERT INTO extension_control(user_id,safe,generation) VALUES(?,0,1) "
            "ON CONFLICT(user_id) DO UPDATE SET generation=generation+1", (user_id,))
        conn.commit()
        return True
