# Project worker model routing and promotion

See [architecture](architecture.md) for project supervision and model priority.

- **Project model routing** applies to supervision turns. Set an account
  default in *Sharing the model* or override it on an active project. The
  next worker turn, periodic review and explicit worker question read the
  project override first. Automatic uses a configured subagent and otherwise
  uses main. Schedules and housekeeping keep their own endpoint policies.
  - *Main only* waits for main. *Subagent only* reports errors without
    using main. Configure a subagent before selecting a subagent-only or
    fallback route. A missing routing endpoint defers the project with one
    visible note in its chat and retries; it does not fail the project.
  - *Main with subagent overflow* checks capacity at each request. If main
    is busy or reserved for chat and another endpoint is free, the worker
    uses it. If both are full, it waits for a slot on either. A cooling-off
    endpoint is unavailable during this selection: the free endpoint is
    used, and a busy non-cooling endpoint is waited for. Overflow waiters
    keep one place in line across both endpoints, and a preemption
    reservation is honoured whichever endpoint carried the call. The same URL
    shares one capacity pool. Without a subagent this mode uses main.
    The conversation, context window, compaction and output budget stay
    with the turn. Set the context window to fit both models.
  - *Subagent with main fallback* retries once on main on an eligible
    connection error or client refusal before tools run. The switch is
    visible in the worker transcript; periodic review and worker-question
    calls stay hidden. Throttling and server errors keep the existing
    background retry policy.
- **Competence-based project worker promotion** is separately opt-in under
  Settings → Agent → *Sharing the model*. Choose a fixed Agent or Subagent
  default (the latter resolves to Agent if no subagent is configured), or
  keep the existing routing modes. An explicit project routing override uses
  legacy routing for its next stint. A fixed worker role is pinned for the
  whole stint, including restarts and preemption; changes to the fixed default
  select the next managed stint. Switching from legacy routing into fixed mode
  takes effect on the next worker turn. No transport fallback or overflow applies in fixed
  mode. When enabled at the start of a subagent stint, the periodic manager
  can use the agent model to assess the actual worker transcript, giving a
  reason and citing a supplied event. No evidence access or withdrawn
  promotion permission means no new promotion. Only the same active stint
  can be promoted, once, in the successful review transaction. The worker
  then uses the agent model at the next safe model-round boundary, retaining
  the conversation and completed tool results. The owner can inspect the
  initial choice and promotion reason in Projects and its manager review
  history. Turning promotion off does not demote a worker already promoted.
  Legacy routing, explicit worker questions, and owner acceptance remain
  separate. Set the context window to fit the configured models.
