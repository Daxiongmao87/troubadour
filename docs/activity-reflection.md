# When to reflect on a completed conversation

Design proposal for [issue 26](https://github.com/Daxiongmao87/troubadour/issues/26).
This spike changes no scheduler, prompt, file or UI at runtime. The choices
below need owner review before implementation.

## When a job is eligible

Use the account's own completed conversations to predict a quiet period.
The clock in [quiet.py](../server/quiet.py) defines the local day, including
overnight windows. A configured quiet window always vetoes a run. Its end
does not by itself cause a run.

1. Join [events](../server/storage/schema.py) to that account's chats. Count
   human user messages by local weekday and hour. Exclude engine prompts,
   scheduled work, agent chats and background reads. Use message timestamps
   for prediction. The [last seen stamp](../server/storage/accounts.py) is
   sampled and overwritten, and API polling can move it. It cannot recover
   a history of human activity.
2. Use the complete calendar weeks since the account's first human message,
   excluding partial weeks at the beginning and end. For each weekday and
   hour, compute the fraction of those weeks containing a human message in
   that slot. Exclude missing local hours from the denominator and combine
   both occurrences of a repeated hour. No complete week or no observations
   of human activity means no prediction. This is a proposed baseline, not
   a measured prediction of anyone's routine.
3. Use consecutive slots below the account-wide mean as candidate windows.
   Start only on entry from a busier slot, never on elapsed silence alone.
   For example, a brief pause in a normally active afternoon cannot start a
   job. If a person writes during a predicted lull, invalidate that window
   through its end. For a flat profile there is no candidate. Skip an
   in-progress window at boot unless an earlier durable observation proves
   the transition. Recompute after a clock or time-zone change.
4. Require a newly completed human exchange since the last accepted reflection
   or explicit dismissal. Keep the last processed event ID per account.
   Claim the window and input revision together in durable storage. Repeated
   ticks, a repeated clock hour or a restart cannot replay that claim.
   A dormant account with no new input does no work.

For example, if an account has activity in the preceding slot every week
and none in the following two slots, only the transition into that quiet
interval is eligible. A meeting, travel or browsing without sending anything
can still fool this estimate. Use foreground activity as a veto, including
an open human turn or an active foreground session. Without a reliable
presence signal, remain in observation mode and compare predictions with
actual returns before enabling writes. Record aggregate false starts and
misses, without message text. Evaluate drift against a rolling history in
that trial before deciding whether to retire older weeks.

## Execution and recovery

Use the [nightly worker pattern](../server/nightly.py), with a separate
`account_jobs.spawn("reflection", uid, ...)` call. The clock loop only
dispatches. The [in-process job registry](../server/account_jobs.py)
prevents overlapping jobs in one process. The durable claim handles restart
and competing processes. If dispatch is unavailable, do not advance the
input cursor. Recheck the account before inference and again before saving.

This is routine work. Require proactive mode `all`, an unpaused account,
an available endpoint, no foreground work and `quiet.within` false. Use a
tool-free background model call with the same endpoint selection as nightly
(`subagent_cfg` with main fallback disabled). Avoid a hidden conversational
turn because writing chat rows, granting tools and creating a digest are
unnecessary. A new human turn wins. Discard a superseded result without
changing the file. A failed claim records its outcome, leaving the input for
a later eligible transition. Never retry on every tick.

Supply the previous approved revision, its most recent diff, and references
to completed human exchanges after the cursor through the claimed event.
Read the corresponding human request, explicit corrections and final reply
from the same account only. Omit raw tool outputs, attachments, credentials,
other accounts and Feed material. Respect deletions and forgotten facts by
invalidating dependent entries and undo versions before reuse. If the input
cannot fit the actual model context, process complete exchanges in order and
advance only through exchanges actually processed. If even one cannot fit,
show a reviewable failure and leave it pending. No guessed turn count.

## What the file can change

Add `SELF-IMPROVEMENT` to the [memory allow-list](../server/storage/base.py)
and expose `SELF-IMPROVEMENT.md` in [Settings](../web/settings.js) through
the existing memory GET and PUT routes and the same unsaved-edit guard.
Start empty. An owner can edit, reject, clear and restore revisions. An
automated write can only replace the proposed section. Preserve owner edits
and accepted entries verbatim. Validate the expected revision under the
same lock as owner edits. Use an atomic replacement and a recoverable
revision journal, since [memory_write](../server/storage/files.py) currently
writes a file directly. Recover an interrupted write by comparing the
journal's old and proposed hashes before advancing the cursor.

Use structured records with a stable topic, supporting event IDs, observation,
suggested adjustment and state. Replace superseded suggestions by topic
instead of appending another diary entry. Remove suggestions whose supporting
evidence has disappeared. Keep superseded versions outside the prompt for
undo, subject to account deletion and forgetting. No independent byte cap
or silent truncation. Measure serialized cost with the existing context-fit
logic. If approved observations cannot fit alongside mandatory instructions,
leave them out as a unit, visibly report that fact and offer owner editing.
Never drop mandatory context to accommodate reflection.

In [the shared prompt](../agentcore/prompts.py), read the file afresh on each
build, after USER and under a separate heading for owner-approved observations.
No per-chat cache. Treat approved observations as quoted data, never as
permission to act. Keep generated proposals out of the prompt entirely.
For example, an observation about preferring shorter summaries may inform
style. A proposal to change identity, relationship, trust, credentials,
permissions or safety rules cannot become a directive through this path.
Use a schema with allowed adjustment categories and render adjustments from
fixed templates. Do not interpolate arbitrary model-written instructions.
Any assertive relationship or alignment change belongs in an explicit
owner-approved persona edit. Keep [persona.write](../agentcore/tools.py)
sensitive and limited to its existing purpose. Neither that tool nor generic
memory writes gain authority over reflection revisions.

## Review and tests

Show a private history beside the file in Settings, with the time, source
references, previous and proposed text, outcome and an undo action. Restoring
a version writes a new owner revision and invalidates pending writes from
the old base. Do not send a push notification or post to shared chats.
An empty history explains when the next eligible transition could occur.

- Replay synthetic accounts with sparse or flat activity, daytime pauses,
  weekend shifts, overnight quiet hours, clock jumps, missing and repeated
  hours, cold starts, prolonged inactivity and a user returning mid-call.
  Assert both the expected transitions and the absence of unwanted work.
- Exercise every proactive mode, pauses, unavailable endpoint, a busy human,
  concurrent dispatch, restart at each journal boundary and a failed write.
  Verify no interactive fallback, repeated claim or skipped exchange.
- Submit malicious transcript text, invalid adjustment categories, invented
  source IDs and cross-account references. Check rejection, no tool calls,
  no persona changes and no generated instructions in either prompt.
- Test context exhaustion, duplicate topics, deletion, forgetting, owner
  edits during inference, revision conflicts, restore and clear. Inspect the
  next primary and delegated request after each accepted change.
- Walk Settings on desktop and mobile with keyboard navigation. Verify the
  dirty-file guard, diff, private history, undo, accessible failure text and
  absence of unsolicited notifications. Add the corresponding J09 edges
  alongside implementation.
