"""System prompt assembly: purpose line, persona files, skills, sandbox."""
import datetime


def system(user_id, store):
    """Build the system prompt (contract: fixed first line)."""
    soul = store.memory_read(user_id, "SOUL")
    identity = store.memory_read(user_id, "IDENTITY")
    memory = store.memory_read(user_id, "MEMORY")
    lines = [
        "Your purpose is to make your user's life better.",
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
        "memory.write to remember durable facts. Call read_skill when a "
        "cataloged skill matches the task.",
        "To run a command that needs a stored credential, call "
        "secret.exec with the secret's name; the value is fed to the "
        "command's stdin and never appears in your context or output.",
        "You may surface a Feed item with feed.post when the result is "
        "genuinely helpful and worth the interruption - at most one per "
        "night; the user's proactive dial decides whether it arrives.",
    ]
    skills = store.skills_list(user_id)
    if skills:
        lines.append("")
        lines.append("Skills:")
        for s in skills:
            lines.append(f"- {s['skill_id']}: {s['description']}")
    for name, text in (("Persona (SOUL)", soul), ("Identity", identity),
                       ("Memory", memory)):
        text = (text or "").strip()
        if text:
            lines.extend(["", f"## {name}", text])
    return "\n".join(lines)
