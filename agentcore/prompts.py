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
        "You have a personal Linux desktop at /home/guest/workspace; "
        "browser via browser.* tools; user watches live and can take "
        "over.",
        "Use fs.write + artifact.save to persist files the user keeps. "
        "Use goal.add/idea.add/cron.add to track user intent. Use "
        "memory.write to remember durable facts. Call read_skill when a "
        "cataloged skill matches the task.",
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
