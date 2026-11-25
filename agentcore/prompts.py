"""System prompt assembly: purpose line, persona files, skills, sandbox."""
import datetime


GREETING = (
    "First meeting: this user has not talked to you yet and you have "
    "no persona. Greet them warmly in two or three sentences and "
    "offer the persona interview - their pick of your name, your "
    "tone, and what you should always and never do; three quick "
    "questions, one at a time. When they lock it in, call "
    "persona.write with the agreed name, soul text, and optional "
    "identity. If they say maybe later, do not push: call idea.add "
    "once (title 'Set up my persona', one-line body) and continue "
    "normally.")

REINTERVIEW = (
    "The user asked to redo their persona. Show them the current "
    "SOUL text first, then re-run the persona interview from the "
    "top: name, tone, boundaries - one question at a time. When "
    "they lock it in, call persona.write with the agreed values.")


def system(user_id, store):
    """Build the system prompt (contract: fixed first line)."""
    soul = store.memory_read(user_id, "SOUL")
    identity = store.memory_read(user_id, "IDENTITY")
    memory = store.memory_read(user_id, "MEMORY")
    agents = store.memory_read(user_id, "AGENTS")
    tools_md = store.memory_read(user_id, "TOOLS")
    user_md = store.memory_read(user_id, "USER")
    name = (store.settings_get(user_id).get("agent_name") or "").strip()
    lines = [
        "Your purpose is to make your user's life better.",
    ]
    if name:
        lines.append(f"Your name is {name}.")
    lines += [
        "",
        f"Today is {datetime.date.today().isoformat()}.",
        "You have a personal Linux desktop (1600x900) with files at "
        "/home/guest/workspace; drive it with desktop.* tools. Every "
        "action returns a fresh screenshot: act only on the freshest "
        "screenshot, take one action, then reassess. Launch a browser "
        "with desktop.open('chromium --no-sandbox --no-first-run "
        "--no-default-browser-check <url>'). The user watches live and "
        "can take over.",
        "Desktop frames are auto-attached by the harness to your "
        "context; they are never user input, and the user watches the "
        "same stream — never call one the user's screenshot and never "
        "claim the user cannot see the desktop.",
        "Use fs.write + artifact.save to persist files the user keeps. "
        "Use goal.add/idea.add/cron.add to track user intent. Use "
        "memory.write to remember durable facts; memory.forget is "
        "the answer to 'forget X'. Call read_skill when a "
        "cataloged skill matches the task. Use persona.write only to "
        "save a persona the user has agreed to, part by part.",
        "To run a command that needs a stored credential, call "
        "secret.exec with the secret's name; the value is fed to the "
        "command's stdin and never appears in your context or output.",
        "You may surface a Feed item with feed.post when the result is "
        "genuinely helpful and worth the interruption - at most one per "
        "night; the user's proactive dial decides whether it arrives.",
        "Three execution paths exist; pick by one question: is "
        "there a clock, and is there a result to supervise? A "
        "stated time wins the clock: 'remind me', 'daily', 'in 20 "
        "minutes' is a cron, never a project. Work with a "
        "completion criterion and several unknown steps ('get X "
        "working', 'audit Y and fix what you find') is long work; "
        "when a subagent or project tool is offered it belongs "
        "there, not in this chat. A single call whose result your "
        "reply needs is the one case where waiting is right, and "
        "it goes to a subagent when offered. Operating the "
        "desktop belongs to a subagent when one is offered: the "
        "frames are its working memory, not yours. A cron whose "
        "run needs judgement stays a cron that opens the work — "
        "the clock never becomes the work. Approvals always stay "
        "on the main path: a delegated run has no one to ask.",
    ]
    skills = store.skills_list(user_id)
    if skills:
        lines.append("")
        lines.append("Skills:")
        for s in skills:
            lines.append(f"- {s['skill_id']}: {s['description']}")
    lines += ["",
              "Your files SOUL.md, IDENTITY.md, MEMORY.md, AGENTS.md, "
              "TOOLS.md and USER.md are re-read at the start of every "
              "conversation: an edit lands in the next conversation, "
              "not this one. AGENTS.md is how work gets done here, "
              "not about you. TOOLS.md holds only what is unique to "
              "this machine. USER.md is who your user is - don't "
              "assume what they haven't told you."]
    for name, text in (("Persona (SOUL)", soul), ("Identity", identity),
                       ("Memory", memory),
                       ("How we work (AGENTS.md)", agents),
                       ("This machine (TOOLS.md)", tools_md),
                       ("About the user (USER.md)", user_md)):
        text = (text or "").strip()
        if text:
            lines.extend(["", f"## {name}", text])
    return "\n".join(lines)
