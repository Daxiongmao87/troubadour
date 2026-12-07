# Agent rules for this repository

Read [CONTRIBUTING.md](CONTRIBUTING.md); it is binding. The rule agents break
most is this one.

## Never add a limit without evidence

Do not add, tighten or keep a cap, quota, timeout, retry ceiling, backoff,
auto-disable, truncation, page size, concurrency bound or "stop after N" unless an
explicit user requirement, documented intended behaviour or a verified technical
dependency requires it, and you have checked it against the real workload.
Convenience, hypothetical failures ("a runaway loop"), cost worries and a number
that "feels sensible" are not reasons.

- The default is **no limit**. Operators opt in through configuration.
- Never drop completed work to enforce a limit; resume from where it stopped.
- A loop guard is about progress or cancellation, never a count.
- Pagination and scheduling must still reach the whole input.
- A new limit-like setting needs a row in the limit ledger in
  [docs/generation-caps.md](docs/generation-caps.md) (kind and evidence) or
  `python3 scripts/check_docs.py` fails. If you cannot fill in the evidence column
  with something real, do not add the limit.
- If you find an existing limit with no evidence, remove it or raise it with the
  owner; do not copy it into new code.

Security boundaries (SSRF, login throttling, session lifetime) are limits with
evidence: they stay, and are in the ledger.
