"""Skill discovery: SKILL.md front matter under the sandbox config dir."""
import re
from pathlib import Path


def _front_matter(text):
    lines = text.splitlines()
    meta, body = {}, lines
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                for m in lines[1:i]:
                    key, _, val = m.partition(":")
                    if key.strip():
                        meta[key.strip().lower()] = val.strip()
                body = lines[i + 1:]
                break
    return meta, "\n".join(body).strip()


def _skills_dir(sandbox_root, user_id):
    return (Path(sandbox_root) / str(user_id) / "config" / ".troubadour"
            / "skills")


def scan(sandbox_root, user_id):
    """Return [{skill_id, description, path}] from SKILL.md front matter."""
    out = []
    root = _skills_dir(sandbox_root, user_id)
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        md = d / "SKILL.md"
        if not md.is_file():
            continue
        meta, _ = _front_matter(md.read_text(errors="replace"))
        out.append({"skill_id": meta.get("name") or d.name,
                    "description": meta.get("description", ""),
                    "path": str(md)})
    return out


def load_skill(sandbox_root, user_id, skill_id):
    """Body text after front matter; '' when absent."""
    sid = re.sub(r"[^A-Za-z0-9._-]", "", skill_id or "")
    md = _skills_dir(sandbox_root, user_id) / sid / "SKILL.md"
    if not md.is_file():
        return ""
    _, body = _front_matter(md.read_text(errors="replace"))
    return body
