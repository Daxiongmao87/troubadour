# Chat rewind (legacy stored events)

Removed in #313: the **Edit & resend** and **Regenerate** controls and
`POST /api/chats/{id}/rewind`. Editing or regenerating message text does
not undo what an agentic turn did (files written, commands run, approvals
given, messages sent), so neither control pretended to. The Up arrow in
an empty composer still recalls the last message the user typed into the
composer, with its attachments, as an ordinary new message.

What stays is read-side only. A `rewind` event stored by the removed
controls marks a range that leaves the model's view, the same way a
`summary` event's `covers_to` windows the replay after compaction. The
chat log stays append-only: nothing is deleted or rewritten.

A rewind at seq `r` withdraws every row with `from_seq < seq < r`
(`agentcore/rewind.py`). The rewind row itself stays visible unless a
later rewind withdraws it. Rewinds nest: a summary or an earlier rewind
written inside a withdrawn range no longer counts.

Where the rewind row sits, the model sees one system message:

> [harness note] The user rewound the conversation here: the messages that
> followed were withdrawn and are no longer part of it. Anything those turns
> did (files written, commands run, approvals given, messages sent) was not
> undone.

Rewinding changes what the model reads, not the world. Files, commands,
approvals and outbound messages from withdrawn turns stay done, and the
note says so.

## In the chat

`web/chat-rewind.js` draws the stub only: the rows a stored `rewind`
withdrew collapse into one row reading "N messages replaced — side
effects were not undone". Opening it shows them, without controls and
with their cards inert. The same row appears after a reload and on any
other device, because all three draw it from the stored `rewind` events
with the rule above. The Up arrow is listed in the chat's **Keyboard
shortcuts** dialog (the `?` button in the chat bar); it does nothing with
a draft or attachment present, during input-method composition, with a
menu or dialog open, or while a message is queued.

## Who honours a rewind

Every place that reads a chat's events, and whether it skips withdrawn rows.

| Reader | Honours rewinds | Why |
| --- | --- | --- |
| `agentcore/fold.py` `_replay` (the model's history) | yes | The point of the feature. |
| `agentcore/fold.py` compaction read | yes | A summary must not fold withdrawn rows back in. |
| `agentcore/tools.py` `chat.read`, `chat.recall`, `chat.read_at` | yes | The agent reading its own chats should see the conversation the model sees. A withdrawn `chat.read_at` handle answers like a missing one. |
| `server/acceptance.py` `turn_events` (used by `server/supervisor.py` and `server/work_cycle_engine.py` to find the checks a turn ran) | yes | It takes the rows after the newest `user_message`. After a regen that message is the kept one, before the withdrawn turn, so withdrawn rows are dropped first; otherwise the withdrawn turn's checks would count as this turn's. |
| `server/card_routes.py` card actions | yes | A card in a withdrawn range answers `409`; an answer would reach the model without its question. |
| `server/ws.py` and `GET /api/chats/{id}/events` | no | The browser gets the full log and `web/chat-rewind.js` applies the same rule for display, so the user can still open what was withdrawn. |
| `server/engine.py` turn-end readers, `server/supervisor.py` `_finish_project`, `server/engine_cron.py`, `server/nightly.py`, `server/trigger_runtime.py` | no | They read from the seq taken when their turn started. |
| `server/reply_surface.py` | no | It surfaces the newest completed reply, which follows the rewind. |
| `server/chat_titles.py` | no | Titles are a label for the chat; withdrawn text may still shape one. |
| `agentcore/project_tools.py` evidence, `server/project_routes.py` | no | Project evidence is a record of what ran, and withdrawn turns did run. |
