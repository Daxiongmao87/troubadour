"""Per-user saved reusable card templates (gh #32).

Each template is stored in SQLite (scoped by user_id) and mirrored to a
readable JSON file under ``<SANDBOX_ROOT>/<user_id>/config/workspace/cards/``
so the agent can inspect or edit templates alongside skills. Emitting a saved
template still runs full declarative catalog validation after placeholder
substitution (a template can never bypass web/cards.schema.json).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .. import config
from .base import StoreError, _rolls_back

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MAX_SPEC_BYTES = 100_000
_MAX_DESC = 240


def _clean_name(raw: str) -> str:
    name = str(raw or "").strip().lower()
    if not _NAME_RE.match(name):
        raise StoreError(
            "template name must be 1..64 lowercase letters, digits, hyphens, or underscores"
        )
    return name


class CardTemplatesMixin:
    """CRUD for saved card templates, mirrored to workspace/cards/<name>.json."""

    @staticmethod
    def _card_template_path(user_id: int, name: str) -> Path:
        base = Path(config.SANDBOX_ROOT) / str(user_id) / "config" / "workspace" / "cards"
        base.mkdir(parents=True, exist_ok=True)
        return base / f"{name}.json"

    @_rolls_back
    def card_template_save(self, user_id: int, name: str, spec: dict,
                           description: str = "") -> dict:
        clean = _clean_name(name)
        if not isinstance(spec, dict):
            raise StoreError("template spec must be a JSON object")
        spec_json = json.dumps(spec, ensure_ascii=False, indent=2)
        if len(spec_json.encode("utf-8")) > _MAX_SPEC_BYTES:
            raise StoreError("template spec exceeds size limit")
        desc = str(description or "").strip()[:_MAX_DESC]
        now = self._now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO card_templates (user_id, name, description, spec_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id, name) DO UPDATE SET "
                "description = excluded.description, "
                "spec_json = excluded.spec_json, "
                "updated_at = excluded.updated_at",
                (user_id, clean, desc, spec_json, now),
            )
            self._conn.commit()
        try:
            self._card_template_path(user_id, clean).write_text(spec_json + "\n", encoding="utf-8")
        except OSError:
            pass
        return self.card_template_get(user_id, clean)

    def card_template_list(self, user_id: int) -> list[dict]:
        rows = self._conn.execute(
            "SELECT name, description, spec_json, updated_at "
            "FROM card_templates WHERE user_id = ? ORDER BY name",
            (user_id,),
        ).fetchall()
        out = []
        for r in rows:
            try:
                spec = json.loads(r["spec_json"])
            except ValueError:
                spec = {}
            out.append({
                "name": r["name"],
                "description": r["description"],
                "spec": spec,
                "updated_at": r["updated_at"],
            })
        return out

    def card_template_get(self, user_id: int, name: str) -> dict | None:
        try:
            clean = _clean_name(name)
        except StoreError:
            return None
        row = self._conn.execute(
            "SELECT name, description, spec_json, updated_at "
            "FROM card_templates WHERE user_id = ? AND name = ?",
            (user_id, clean),
        ).fetchone()
        if not row:
            return None
        try:
            spec = json.loads(row["spec_json"])
        except ValueError:
            spec = {}
        return {
            "name": row["name"],
            "description": row["description"],
            "spec": spec,
            "updated_at": row["updated_at"],
        }

    @_rolls_back
    def card_template_delete(self, user_id: int, name: str) -> bool:
        try:
            clean = _clean_name(name)
        except StoreError:
            return False
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM card_templates WHERE user_id = ? AND name = ?",
                (user_id, clean),
            )
            self._conn.commit()
        try:
            self._card_template_path(user_id, clean).unlink(missing_ok=True)
        except OSError:
            pass
        return cur.rowcount > 0
