# Chat rewind (edit and regenerate)

A user can withdraw the tail of a chat from one of their own messages and
either send an edited version of it (`edit`) or ask for a fresh answer to it
as it stands (`regen`). The chat log stays append-only: nothing is deleted or
rewritten. A `rewind` event marks the range that leaves the model's view, the
same way a `summary` event's `covers_to` windows the replay after compaction.

## The request

`POST /api/chats/{chat_id}/rewind` with a JSON body:

| Field | Meaning |
| --- | --- |
| `to_seq` | The seq of a visible `user_message` the user typed (not an engine note or guidance). A JSON integer: `true`, `2.9` and `"2"` are refused, not rounded. |
| `mode` | `edit` or `regen`. |
| `text` | `edit` only: the replacement text. Must not be empty. |
| `attachments` | `edit` only, optional: the user's own upload ids, each a JSON integer. |
| `qid` | `edit` only, optional: a positive integer echoed on the new message, as on a normal send. |

Answers:

- `200 {from_seq, to_seq, mode}`: the rewind is stored and the turn has started.
- `404`: the chat is not the caller's.
- `400`: `to_seq` is not an integer or not a visible user message of this
  chat, the mode is unknown, `text` is not a string or `attachments` not a
  list, the edit is empty, or an attachment id is not an integer, is too
  large for the database, or is not the caller's.
- `409`: a turn is running or messages are queued (stop it first), the agent
  is paused, or the message is already summarised by compaction and cannot
  be un-folded.
- `503`: the server is fenced for an update; nothing was written.

## What is stored

`edit` stores `rewind {from_seq: to_seq - 1, to_seq, mode: "edit"}` and then
the new `user_message`, which starts a turn like any send. `regen` stores
`rewind {from_seq: to_seq, to_seq, mode: "regen"}` and starts a turn on the
kept message without storing a second copy of it.

A rewind at seq `r` withdraws every row with `from_seq < seq < r`
(`agentcore/rewind.py`). The rewind row itself stays visible unless a later
rewind withdraws it. Rewinds nest: a summary or an earlier rewind written
inside a withdrawn range no longer counts.

Where the rewind row sits, the model sees one system message:

> [harness note] The user rewound the conversation here: the messages that
> followed were withdrawn and are no longer part of it. Anything those turns
> did (files written, commands run, approvals given, messages sent) was not
> undone.

Rewinding changes what the model reads, not the world. Files, commands,
approvals and outbound messages from withdrawn turns stay done, and the note
says so.

## Who honours a rewind

Every place that reads a chat's events, and whether it skips withdrawn rows.

| Reader | Honours rewinds | Why |
| --- | --- | --- |
| `agentcore/fold.py` `_replay` (the model's history) | yes | The point of the feature. |
| `agentcore/fold.py` compaction read | yes | A summary must not fold withdrawn rows back in. |
| `agentcore/tools.py` `chat.read`, `chat.recall`, `chat.read_at` | yes | The agent reading its own chats should see the conversation the model sees. A withdrawn `chat.read_at` handle answers like a missing one. |
| `server/acceptance.py` `turn_events` (used by `server/supervisor.py` and `server/work_cycle_engine.py` to find the checks a turn ran) | yes | It takes the rows after the newest `user_message`. After a regen that message is the kept one, before the withdrawn turn, so withdrawn rows are dropped first; otherwise the withdrawn turn's checks would count as this turn's. |
| `server/card_routes.py` card actions | yes | A card in a withdrawn range answers `409`; an answer would reach the model without its question. |
| `server/ws.py` and `GET /api/chats/{id}/events` | no | The browser gets the full log and renders the rewind marker itself, so the user can still see what was withdrawn. |
| `server/engine.py` turn-end readers, `server/supervisor.py` `_finish_project`, `server/engine_cron.py`, `server/nightly.py`, `server/trigger_runtime.py` | no | They read from the seq taken when their turn started. A rewind is refused while a turn runs, so that seq is after any rewind row. |
| `server/reply_surface.py` | no | It surfaces the newest completed reply, which follows the rewind. |
| `server/chat_titles.py` | no | Titles are a label for the chat; withdrawn text may still shape one. |
| `agentcore/project_tools.py` evidence, `server/project_routes.py` | no | Project evidence is a record of what ran, and withdrawn turns did run. |

## Limits

- Messages already folded into a summary cannot be rewound (`409`).
- `edit` stores the rewind row before the new message. If writing that message
  then fails, the old turn stays withdrawn with no new message in its place.
  The chat is released, so the user can send again.
- Until the chat UI (#259) lands, the browser shows a `rewind` event as a
  plain system row.
