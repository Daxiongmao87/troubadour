"""Per-account settings: endpoint, policy, proactive dial, token ratio.

One mixin of :class:`server.db.Store` (see server/db.py): it holds no state
of its own and reaches the connection, the lock and the other mixins' methods
through ``self``.
"""

import json

from agentcore.loop_subagent import PROJECT_MODES

from .base import (
    MAX_PROMPT,
    MAX_SETTING,
    StoreError,
    _TEXT_SETTINGS,
    _rolls_back,
    _text,
    _valid_hhmm,
)

#: Canonical Android/device notification categories (#40).
#: Kept in storage so both API routes and persistence enforce one closed list.
NOTIFICATION_CATEGORIES = (
    "chat_reply",
    "project_updates",
    "project_complete",
    "approvals",
    "failures",
    "scheduled_updates",
    "feed_items",
)


def _normalize_notification_prefs(raw) -> dict:
    """Parse and normalize a stored or submitted notification_prefs payload."""
    data = {}
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = parsed
        except ValueError:
            data = {}
    elif isinstance(raw, dict):
        data = raw
    enabled = bool(data.get("enabled", True))
    cats_in = data.get("categories") if isinstance(data.get("categories"), dict) else {}
    categories = {k: bool(cats_in.get(k, True)) for k in NOTIFICATION_CATEGORIES}
    return {"enabled": enabled, "categories": categories}


class SettingsMixin:
    """One row of settings per account (plus the Feed prompt that lives beside them)."""

    def heartbeat_observations(self, user_id):
        """Read the last reported heartbeat conditions for this account."""
        row = self._conn.execute(
            "SELECT observations FROM heartbeat_observations WHERE user_id = ?",
            (user_id,)).fetchone()
        return json.loads(row["observations"]) if row else {}

    @_rolls_back
    def heartbeat_observations_put(self, user_id, observations):
        """Keep incident identities across process restarts."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO heartbeat_observations VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET observations = excluded.observations",
                (user_id, json.dumps(observations)))
            self._conn.commit()

    def settings_get(self, user_id):
        row = self._conn.execute(
            "SELECT base_url, api_key, model, policy, show_reasoning, "
            "vision, "
            "proactive, quiet_hours, nightly_last, "
            "nightly_compose_last, paused, "
            "compact_chars, cross_chat_reads, agent_name, agent_avatar, greeted_at, "
            "context_window, context_window_detected, token_ratio, "
            "subagent_base_url, subagent_api_key, subagent_model, "
            "user_first, llm_concurrency, subagent_concurrency, project_routing, "
            "feed_research_last, scrolling_headlines, scrolling_headlines_chars, "
            "scrolling_headlines_days, show_feed_count "
            "FROM settings "
            "WHERE user_id = ?",
            (user_id,)).fetchone()
        if row is None:
            raise StoreError("user not found")
        out = dict(row)
        out["paused"] = bool(out["paused"])
        out["cross_chat_reads"] = bool(out["cross_chat_reads"])
        out["scrolling_headlines"] = bool(out["scrolling_headlines"])
        out["scrolling_headlines_chars"] = int(out["scrolling_headlines_chars"] or 0)
        out["show_feed_count"] = bool(out.get("show_feed_count", 1))
        out.update(self.project_model_policy(user_id))
        return out

    def feed_prompt_get(self, user_id):
        """Return the account's saved Feed prompt."""
        row = self._conn.execute(
            "SELECT feed_prompt FROM settings WHERE user_id = ?",
            (user_id,)).fetchone()
        if row is None:
            raise StoreError("user not found")
        return row["feed_prompt"]

    @_rolls_back
    def feed_prompt_put(self, user_id, prompt):
        """Save or clear the account's Feed prompt."""
        _text(prompt, "Feed prompt", MAX_PROMPT)
        with self._lock:
            self._conn.execute(
                "UPDATE settings SET feed_prompt = ? WHERE user_id = ?",
                (prompt, user_id))
            self._conn.commit()

    def paused(self, user_id):
        """True when the user has paused their agent (gh #39)."""
        row = self._conn.execute(
            "SELECT paused FROM settings WHERE user_id = ?",
            (user_id,)).fetchone()
        return bool(row and row["paused"])

    @_rolls_back
    def settings_put(self, user_id, fields, *, _setup=None, _profile=None):
        """Update only keys present in ``fields``; "" clears a value.

        An api_key that looks like the GET display mask (leading ****,
        what the Settings UI round-trips back) keeps the stored key
        instead of being written (gh #3). Absent keys keep their value
        (gh #6: presence, not emptiness, means "change").
        """
        cur = self.settings_get(user_id)
        fields = dict(fields)
        # gh #75: both API keys reach the form already masked; the
        # **** round-trip means "keep the stored secret", never
        # "store this".
        for masked in ("api_key", "subagent_api_key"):
            if str(fields.get(masked, "")).startswith("****"):
                fields.pop(masked)
        # gh #58: the calibration map and the discovery cache have
        # dedicated writers; the generic settings form can never
        # round-trip them (same posture as nightly_last).
        fields.pop("token_ratio", None)
        fields.pop("context_window_detected", None)
        fields.pop("feed_research_last", None)
        vals = dict(cur)
        if "paused" in fields and not isinstance(fields["paused"], bool):
            raise StoreError("paused must be true or false")
        if ("cross_chat_reads" in fields
                and not isinstance(fields["cross_chat_reads"], bool)):
            raise StoreError("cross_chat_reads must be true or false")
        if "scrolling_headlines" in fields and type(fields["scrolling_headlines"]) is not bool:
            raise StoreError("scrolling_headlines must be true or false")
        if "show_feed_count" in fields and type(fields["show_feed_count"]) is not bool:
            raise StoreError("show_feed_count must be true or false")
        if "project_promotion" in fields and type(fields["project_promotion"]) is not bool:
            raise StoreError("project_promotion must be true or false")
        for k, v in fields.items():
            if k in ("paused", "cross_chat_reads", "scrolling_headlines", "show_feed_count"):
                vals[k] = bool(v)
            elif k in vals:
                if k in _TEXT_SETTINGS:
                    _text(v, k, MAX_SETTING)
                vals[k] = v
        if vals["policy"] not in ("standard", "cautious"):
            raise StoreError("policy must be standard or cautious")
        if vals["show_reasoning"] not in ("off", "collapsed", "expanded"):
            raise StoreError(
                "show_reasoning must be off, collapsed or expanded")
        if vals["vision"] not in ("off", "auto", "on"):
            raise StoreError("vision must be off, auto or on")
        if vals["project_worker_default"] not in ("", "main", "subagent"):
            raise StoreError("unknown project worker default")
        if vals["project_promotion"] and not vals["project_worker_default"]:
            raise StoreError("choose a fixed worker default before enabling promotion")
        if vals["project_routing"] not in PROJECT_MODES:
            raise StoreError("unknown project routing mode")
        if vals["user_first"] not in ("pause", "off"):
            raise StoreError("user_first must be pause or off")
        for count in ("llm_concurrency", "subagent_concurrency"):
            n = vals[count]
            if isinstance(n, str) and n.strip().isdigit():
                n = int(n.strip())
            if n == "" or n is None:
                n = 0
            if isinstance(n, bool) or not isinstance(n, int) or n < 0:
                raise StoreError(f"{count} must be an integer >= 0")
            vals[count] = n
        if "proactive" in vals and vals["proactive"] is not None:
            if vals["proactive"] not in ("off", "only-important", "all"):
                raise StoreError(
                    "proactive must be off, only-important or all")
        # quiet_hours shape validation
        if "quiet_hours" in vals and vals["quiet_hours"] is not None:
            qh = vals["quiet_hours"]
            if isinstance(qh, str):
                try:
                    qh = json.loads(qh)
                except Exception:
                    raise StoreError("quiet_hours must be an object")
            if not isinstance(qh, dict):
                raise StoreError("quiet_hours must be an object")
            if "on" not in qh or not isinstance(qh["on"], bool):
                raise StoreError("quiet_hours.on must be bool")
            for key in ("start", "end"):
                v = qh.get(key)
                if not isinstance(v, str) or not _valid_hhmm(v):
                    raise StoreError(
                        "quiet_hours.start/end must be HH:MM")
            vals["quiet_hours"] = json.dumps(qh)
        if "proactive" in vals and vals["proactive"] is not None:
            vals["proactive"] = str(vals["proactive"])
        vals.setdefault("proactive", "only-important")
        if vals.get("quiet_hours") is None:
            vals["quiet_hours"] = '{"on":false,"start":"01:00","end":"05:00"}'
        if "compact_chars" in vals:
            cc = vals["compact_chars"]
            # gh #49: 0 means "no local budget" (host default or off);
            # anything else is a positive char count, never a bool.
            if isinstance(cc, bool) or not isinstance(cc, int) or cc < 0:
                raise StoreError("compact_chars must be an "
                                 "integer >= 0")
        vals.setdefault("compact_chars", 0)
        if "context_window" in vals:
            cw = vals["context_window"]
            # gh #58: 0 / "" means auto (resolve per chain); any
            # other value is an explicit window in tokens.
            if cw == "" or cw is None:
                cw = 0
            elif isinstance(cw, str) and cw.strip().isdigit():
                cw = int(cw.strip())
            if isinstance(cw, bool) or not isinstance(cw, int) or cw < 0:
                raise StoreError("context_window must be an "
                                 "integer >= 0")
            vals["context_window"] = cw
        vals.setdefault("context_window", 0)
        days = vals.get("scrolling_headlines_days")
        if days == "":
            days = None
        # JSON numbers must round-trip exactly through the web client.
        if days is not None and (type(days) is not int or not 1 <= days <= 2**53 - 1):
            raise StoreError("scrolling_headlines_days must be a positive whole number or blank")
        if "scrolling_headlines_chars" in vals:
            tc = vals["scrolling_headlines_chars"]
            if tc == "" or tc is None:
                tc = 0
            elif isinstance(tc, str) and tc.strip().isdigit():
                tc = int(tc.strip())
            if isinstance(tc, bool) or not isinstance(tc, int) or tc < 0 or tc > 500:
                raise StoreError("scrolling_headlines_chars must be an integer between 0 and 500")
            vals["scrolling_headlines_chars"] = tc
        vals.setdefault("scrolling_headlines_chars", 0)
        if "agent_name" in vals:
            aname = str(vals["agent_name"] or "").strip()
            if len(aname) > 40:
                raise StoreError("agent_name must be at most 40 characters")
            vals["agent_name"] = aname
        vals.setdefault("agent_name", "")
        if "agent_avatar" in vals:
            av = vals["agent_avatar"]
            if av in (None, "", 0, "0"):
                vals["agent_avatar"] = None
            else:
                if isinstance(av, bool):
                    raise StoreError("agent_avatar must be an attachment id or null")
                # #640: int(inf) and an id SQLite cannot hold (10**30,
                # 1e99) raise OverflowError; they are bad ids like any other.
                try:
                    aid = int(av)
                    att = self.attachment_get(aid)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise StoreError("agent_avatar must be an attachment id or null") from exc
                if not att or att["user_id"] != user_id or not str(att.get("mime") or "").startswith("image/"):
                    raise StoreError("agent_avatar must reference one of your image attachments")
                vals["agent_avatar"] = aid
        vals.setdefault("agent_avatar", None)
        with self._lock:
            if _setup is not None:
                next_step = {"model": "profile", "profile": ""}[_setup]
                changed = self._conn.execute(
                    "UPDATE server_config SET value=?, updated_at=? WHERE key=? AND value=?",
                    (next_step, self._now(), f"setup_step_{user_id}", _setup))
                if not changed.rowcount:
                    raise StoreError("setup changed in another window, reload to continue")
            self._conn.execute(
                "UPDATE settings SET base_url = ?, api_key = ?, model = ?, "
                "policy = ?, show_reasoning = ?, vision = ?, proactive = ?, "
                "quiet_hours = ?, nightly_last = ?, paused = ?, "
                "compact_chars = ?, cross_chat_reads = ?, "
                "context_window = ?, subagent_base_url = ?, "
                "subagent_api_key = ?, subagent_model = ?, "
                "project_routing = ?, user_first = ?, llm_concurrency = ?, "
                "subagent_concurrency = ?, scrolling_headlines = ?, "
                "scrolling_headlines_chars = ?, scrolling_headlines_days = ?, show_feed_count = ?, "
                "agent_name = ?, agent_avatar = ? "
                "WHERE user_id = ?",
                (vals["base_url"], vals["api_key"], vals["model"],
                 vals["policy"], vals["show_reasoning"], vals["vision"],
                 vals["proactive"], vals["quiet_hours"],
                 vals.get("nightly_last", 0),
                 1 if vals.get("paused") else 0,
                 int(vals["compact_chars"]),
                 1 if vals.get("cross_chat_reads") else 0,
                 int(vals["context_window"]),
                 vals.get("subagent_base_url", ""),
                 vals.get("subagent_api_key", ""),
                 vals.get("subagent_model", ""),
                 vals["project_routing"], vals["user_first"], int(vals["llm_concurrency"]),
                 int(vals["subagent_concurrency"]), int(vals["scrolling_headlines"]),
                 int(vals["scrolling_headlines_chars"]), days,
                 1 if vals.get("show_feed_count", True) else 0,
                 vals["agent_name"], vals["agent_avatar"],
                 user_id))
            if "project_worker_default" in fields or "project_promotion" in fields:
                self._conn.execute(
                    """INSERT INTO project_model_policy(user_id, default_model, promotion)
                       VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET
                       default_model=excluded.default_model, promotion=excluded.promotion""",
                    (user_id, vals["project_worker_default"], int(vals["project_promotion"])))
            if _setup == "profile" and _profile:
                self._setup_memory(user_id, _profile)
            self._conn.commit()

    @_rolls_back
    def settings_set_nightly_last(self, user_id, value):
        with self._lock:
            self._conn.execute(
                "UPDATE settings SET nightly_last = ? WHERE user_id = ?",
                (float(value), user_id))
            self._conn.commit()

    @_rolls_back
    def settings_set_feed_research_last(self, user_id, value):
        """When the Feed last researched (its own cadence, FEED_REFRESH_S)."""
        with self._lock:
            self._conn.execute(
                "UPDATE settings SET feed_research_last = ? WHERE user_id = ?",
                (float(value), user_id))
            self._conn.commit()

    @_rolls_back
    def settings_set_nightly_compose_last(self, user_id, value):
        """gh #67: the compose half of the nightly pass keeps its own
        cadence: a quiet-hours night composes, queues, and retries
        delivery without re-running composition."""
        with self._lock:
            self._conn.execute(
                "UPDATE settings SET nightly_compose_last = ? "
                "WHERE user_id = ?", (float(value), user_id))
            self._conn.commit()

    # -- gh #58: calibration + discovery write-through --------------------------

    _RATIO_MIN, _RATIO_MAX = 1.5, 8.0

    def settings_token_ratio(self, user_id):
        """The account's measured chars-per-token map, {model: float}.

        Parse-equals-{} on junk: a corrupt map degrades to "no
        samples yet", which the loop reads as the pessimistic
        default, never as an error."""
        row = self._conn.execute(
            "SELECT token_ratio FROM settings WHERE user_id = ?",
            (user_id,)).fetchone()
        if row is None:
            raise StoreError("user not found")
        try:
            data = json.loads(row["token_ratio"] or "{}")
        except (ValueError, TypeError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): float(v) for k, v in data.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)}

    @_rolls_back
    def settings_record_ratio(self, user_id, model, sample):
        """Fold one measured chars/token sample into the model's EMA.

        gh #58: the endpoint's own prompt_tokens against a request
        whose char count we computed is the only honest size signal;
        each turn contributes one sample. The EMA is the 0.8/0.2 mix
        (~5-sample smoothing) so one atypical request cannot flip the
        trigger, and the clamp stops a junk sample (a usage frame
        with the wrong scope) from poisoning it. Returns the new
        value."""
        sample = float(sample)
        sample = max(self._RATIO_MIN, min(self._RATIO_MAX, sample))
        cur = self.settings_token_ratio(user_id)
        prev = cur.get(model)
        new = sample if prev is None else prev * 0.8 + sample * 0.2
        new = max(self._RATIO_MIN, min(self._RATIO_MAX, new))
        cur[model] = new
        with self._lock:
            self._conn.execute(
                "UPDATE settings SET token_ratio = ? WHERE user_id = ?",
                (json.dumps(cur), user_id))
            self._conn.commit()
        return new

    @_rolls_back
    def settings_set_window_detected(self, user_id, window):
        """Remember what /models discovery last said (gh #58).

        The Settings UI shows it as the auto value; 0 means "never
        discovered or undiscoverable"."""
        with self._lock:
            self._conn.execute(
                "UPDATE settings SET context_window_detected = ? "
                "WHERE user_id = ?",
                (int(window), user_id))
            self._conn.commit()

    @_rolls_back
    def set_agent_name(self, user_id, name):
        with self._lock:
            cur = self._conn.execute(
                "UPDATE settings SET agent_name = ? WHERE user_id = ?",
                (name, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("user not found")

    @_rolls_back
    def set_agent_avatar(self, user_id, attachment_id):
        val = None if attachment_id in (None, 0, "") else int(attachment_id)
        if val is not None:
            att = self.attachment_get(val)
            if not att or att["user_id"] != user_id or not str(att.get("mime") or "").startswith("image/"):
                raise StoreError("agent_avatar must reference one of your image attachments")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE settings SET agent_avatar = ? WHERE user_id = ?",
                (val, user_id))
            self._conn.commit()
            if cur.rowcount == 0:
                raise StoreError("user not found")

    def notification_prefs_get(self, user_id):
        """Return normalized device notification preferences for one account (#40)."""
        row = self._conn.execute(
            "SELECT notification_prefs FROM settings WHERE user_id = ?",
            (user_id,)).fetchone()
        raw = row["notification_prefs"] if row else ""
        return _normalize_notification_prefs(raw)

    @_rolls_back
    def notification_prefs_put(self, user_id, body):
        """Validate and persist owner-scoped device notification preferences (#40)."""
        if not isinstance(body, dict):
            raise StoreError("notification preferences must be a JSON object")
        cur = self.notification_prefs_get(user_id)
        enabled = cur["enabled"]
        if "enabled" in body:
            if not isinstance(body["enabled"], bool):
                raise StoreError("enabled must be true or false")
            enabled = body["enabled"]
        categories = dict(cur["categories"])
        if "categories" in body:
            cats_in = body["categories"]
            if not isinstance(cats_in, dict):
                raise StoreError("categories must be a JSON object")
            for key, val in cats_in.items():
                if key not in NOTIFICATION_CATEGORIES:
                    raise StoreError(f"unknown notification category: {key!r}")
                if not isinstance(val, bool):
                    raise StoreError(f"category {key!r} must be true or false")
                categories[key] = val
        updated = {"enabled": enabled, "categories": categories}
        with self._lock:
            res = self._conn.execute(
                "UPDATE settings SET notification_prefs = ? WHERE user_id = ?",
                (json.dumps(updated), user_id))
            self._conn.commit()
            if res.rowcount == 0:
                raise StoreError("user not found")
        return updated
