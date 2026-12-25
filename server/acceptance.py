"""What it takes to submit a project: evidence, an independent reader, a checklist.

A worker's "done" is a claim, and the manager's submission used to be a bare
status flip, which let the manager close a project against a rubric it had
written itself (the spec) without having checked anything. The manager now
only proposes (the owner, the stakeholder, decides), and the proposal has to
be earned. Prompt advice cannot fix
that, because the agent that over-claims already held a written rule against
it. The three checks here live where an agent that wants to close the project
cannot argue past them:

1. **Evidence from the manager's own turn.** ``project.submit`` must cite the
   checks the manager ran itself; each cited item must appear as a tool call
   in the manager's current turn (not the worker's transcript), so a worker's
   report cannot be laundered into a submission.
2. **An independent reader** sees only the owner's ask, the spec and what
   those checks printed -- not the manager's summary -- and names one
   requirement they do not show, or says NONE. An objection refuses the
   submission once and is shown verbatim; a second attempt goes through with the
   objection recorded beside the verdict.
3. **A ``not_done`` statement**, required, travels to the owner beside the
   submission.
4. **A checklist the manager committed to up front**, each criterion tagged
   with its origin (the owner's words, or the manager's own idea). A project
   that has one cannot be submitted without a verdict on every criterion, an
   owner-stated criterion cannot be submitted unmet, and the card to the owner
   says which criteria the manager chose itself and whether any came from the
   owner's own ask: the distance between the manager's rubric and the owner's
   request is computed here, not left to the manager to mention.

The functions are pure over the event log so they can be tested without a
model; the reader call takes the client as an argument.
"""
from __future__ import annotations

import json

from agentcore.rewind import drop_rewound

#: How many trailing events of the manager's chat are searched for the
#: current turn. A turn is a handful of rows; this bounds the read on a chat
#: with thousands.
TAIL = 400
#: Characters of one check's output the reader is shown, and in total.
OUT_EACH = 1200
OUT_TOTAL = 8000

READER_SYSTEM = (
    "You are an independent reviewer. You were not part of this work, and "
    "you have not seen the author's own summary of it. You are given (1) "
    "what the owner asked, in their own words, if known; (2) the spec the "
    "work was done against; (3) the commands the author ran themselves and "
    "what they printed. Find ONE requirement in the ask or the spec that "
    "these outputs do not demonstrate. Reply with one sentence naming that "
    "requirement and why the outputs fall short, or with exactly NONE if "
    "every requirement is demonstrated. Do not invent requirements, do not "
    "praise, and do not accept the author's word for anything the outputs "
    "do not show.")


ORIGINS = ("owner", "manager")
MAX_CRITERIA = 20


def parse_criteria(raw) -> list[dict]:
    """The stored checklist as ``[{"text", "origin"}]``; [] when there is none.

    Accepts the tool's input (a list of ``{text, origin}`` or bare strings)
    or the stored JSON text. A bare string, or an unknown origin, is the
    manager's own: only an explicit ``owner`` claims the owner's words.
    """
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    out = []
    for c in raw if isinstance(raw, list) else []:
        text = str(c.get("text") if isinstance(c, dict) else c or "").strip()
        if not text:
            continue
        origin = str(c.get("origin") or "").lower() if isinstance(c, dict) else ""
        out.append({"text": text[:400],
                    "origin": origin if origin in ORIGINS else "manager"})
    return out[:MAX_CRITERIA]


def check_verdicts(criteria: list[dict], verdicts) -> tuple[list[dict] | None, str]:
    """Pair each criterion with its verdict, or say what is missing.

    Returns ``(rows, "")`` with ``rows = [{text, origin, verdict, how}]`` or
    ``(None, reason)``. A verdict is ``met`` (with ``how``: the check that
    shows it) or ``unmet``; an owner-stated criterion cannot be submitted
    unmet. Criteria are addressed by their 1-based number.
    """
    by_n = {}
    for v in verdicts if isinstance(verdicts, list) else []:
        try:
            by_n[int(v.get("n"))] = v
        except (AttributeError, TypeError, ValueError):
            continue
    rows, missing = [], []
    for i, c in enumerate(criteria, 1):
        v = by_n.get(i)
        verdict = str((v or {}).get("verdict") or "").lower()
        how = str((v or {}).get("how") or "").strip()
        if verdict not in ("met", "unmet") or (verdict == "met" and len(how) < 4):
            missing.append(f"{i}. {c['text']}")
            continue
        rows.append({**c, "verdict": verdict, "how": how})
    if missing:
        return None, ("every criterion needs a verdict (verdicts: a list of "
                      "{n, verdict: met|unmet, how}; 'met' needs how: the "
                      "check that shows it). Missing or incomplete: "
                      + "; ".join(missing))
    blocked = [f"{i}. {r['text']}" for i, r in enumerate(rows, 1)
               if r["verdict"] == "unmet" and r["origin"] == "owner"]
    if blocked:
        return None, ("an owner-stated criterion is unmet, so this is not ready for "
                      "review: " + "; ".join(blocked) + ". Keep working "
                      "(project.note) or ask the owner")
    return rows, ""


def provenance_lines(row: dict, rows: list[dict]) -> list[str]:
    """What the owner should know about whose rubric this was.

    Computed from the stored origins, never from what the manager says.
    """
    out = []
    unmet = [r["text"] for r in rows if r["verdict"] == "unmet"]
    if unmet:
        out.append("Criteria left unmet: " + "; ".join(unmet))
    mine = [r["text"] for r in rows if r["origin"] == "manager"]
    if mine:
        out.append("Criteria your agent chose itself, not from your words: "
                   + "; ".join(mine))
    if row.get("ask") and not any(r["origin"] == "owner" for r in rows):
        out.append("None of the criteria is one you stated: this was judged "
                   "against your agent's reading of your ask, not the ask.")
    return out


def as_list(evidence) -> list[str]:
    """Evidence as a clean list of non-empty strings (a list, or lines)."""
    if evidence is None:
        return []
    if isinstance(evidence, str):
        evidence = evidence.splitlines()
    return [str(e).strip() for e in evidence if str(e).strip()]


def turn_events(store, chat_id: int) -> list[dict]:
    """The manager's current turn, after the most recent user or engine ask."""
    # #258: after a regen the newest user_message is the kept one, before the
    # withdrawn turn; dropping withdrawn rows keeps that turn out of this one
    tail = drop_rewound(store.events_after(
        chat_id, max(0, store.events_last_seq(chat_id) - TAIL)))
    mark = next((i for i in range(len(tail) - 1, -1, -1)
                 if tail[i]["type"] == "user_message"), -1)
    return tail[mark + 1:]


def checks_run(events: list[dict]) -> list[dict]:
    """The non-project tool calls in these events, each with its output."""
    outs = {}
    out_seqs = {}
    for ev in events:
        p = ev.get("payload") or {}
        if ev["type"] == "tool_result":
            cid = p.get("call_id")
            outs[cid] = p
            out_seqs[cid] = ev.get("seq")
    found = []
    for ev in events:
        p = ev.get("payload") or {}
        if ev["type"] != "tool_call" or str(p.get("name", "")).startswith("project."):
            continue
        cid = p.get("call_id")
        result = outs.get(cid, {})
        output = str(result.get("output") or "")
        truncated = bool(result.get("truncated"))
        found.append({"seq": ev.get("seq"),
                      "result_seq": out_seqs.get(cid, ev.get("seq")),
                      "name": p.get("name", ""),
                      "args": json.dumps(p.get("args"), default=str),
                      "ok": result.get("ok"),
                      "output": output,
                      "truncated": truncated,
                      "output_chars": result.get("output_chars")})
    return found


def match(evidence: list[str], checks: list[dict]) -> tuple[list[dict], list[str]]:
    """The checks each cited item points at, and the items nothing matches."""
    matched, missing = [], []
    for item in evidence:
        hit = [c for c in checks
               if item.lower() in f"{c['name']} {c['args']}".lower()]
        if hit:
            matched.extend(h for h in hit if h not in matched)
        else:
            missing.append(item)
    return matched, missing


def _criteria_block(row: dict) -> str:
    cs = parse_criteria(row.get("criteria"))
    if not cs:
        return ""
    return ("THE CHECKLIST (origin in brackets):\n"
            + "\n".join(f"{i}. [{c['origin']}] {c['text']}"
                        for i, c in enumerate(cs, 1)) + "\n\n")


def evidence_detail(matched: list[dict]) -> list[dict]:
    """Snapshot the exact output excerpts shared by the reader and the owner."""
    detail, budget = [], OUT_TOTAL
    for c in matched:
        out = c["output"][:min(OUT_EACH, budget)]
        budget -= len(out)
        detail.append({"cmd": f"{c['name']} {c['args']}", "out": out,
                       "ok": c["ok"],
                       "truncated": bool(c.get("truncated")) or len(out) < len(c["output"])})
    return detail


def reader_messages(row: dict, detail: list[dict]) -> list[dict]:
    """The independent reader's request: ask, spec, outputs; no summary."""
    shown = [f"$ {check['cmd']}\n{check['out']}" for check in detail]
    return [{"role": "system", "content": READER_SYSTEM},
            {"role": "user", "content":
                f"THE OWNER'S ASK: {row.get('ask') or '(not recorded)'}\n\n"
                f"THE SPEC: {row.get('spec')}\n\n"
                + _criteria_block(row) +
                "WHAT THE AUTHOR RAN AND WHAT IT PRINTED:\n"
                + ("\n\n".join(shown) or "(nothing)")}]


def read(chat, cfg: dict, row: dict, detail: list[dict]) -> str | None:
    """The reader's objection, "" for NONE, or None when it could not run
    (an unreachable endpoint must not make projects impossible to close)."""
    try:
        # #42: inherit configured/background timeout rather than hardcoding 120s.
        reply = chat(dict(cfg), reader_messages(row, detail))
    except Exception:  # noqa: BLE001 - fail open, and say so
        return None
    text = str((reply or {}).get("content") or "").strip()
    if not text or text.upper().startswith("NONE"):
        return ""
    return text[:600]
