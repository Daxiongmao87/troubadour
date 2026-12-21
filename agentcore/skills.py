"""Skills: reusable know-how the agent and the owner keep, one folder each.

A skill is ``<id>/SKILL.md`` (front matter ``name`` and ``description``, then
the instructions) plus any scripts or files it needs, under the sandbox's
``/config/.troubadour/skills`` (on the host:
``<sandbox_root>/<uid>/config/.troubadour/skills``). The folder name is the
skill's identity (gh #46: the filesystem is the truth; the DB keeps only the
owner's ``enabled`` switch). The agent lists, reads and writes skills with
skill.list / skill.read / skill.write (gh #10: it had only a blind read by id,
and had to read Troubadour's source to find where a skill goes).
"""
import re
import shlex
from pathlib import Path

from . import builtin_audio, builtin_docs

#: Where skills live, as the agent sees it inside its sandbox.
SANDBOX_DIR = "/config/.troubadour/skills"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
#: Not part of a skill: interpreter caches and hidden files.
_SKIP_FILES = re.compile(r"(^|/)(__pycache__|\.[^/]*)(/|$)")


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


def valid_id(skill_id) -> bool:
    """A folder name: letters, digits, - and _, up to 64, no dots or slashes."""
    return isinstance(skill_id, str) and _ID.fullmatch(skill_id) is not None


def folder(skill_id) -> str:
    """The skill's folder as the agent sees it in its sandbox."""
    return f"{SANDBOX_DIR}/{skill_id}/"


def ensure_root(sandbox_root, user_id, sandbox=None):
    """Create the skills folder when the account's sandbox volume exists (it
    did not exist until something made it, so the agent had nowhere obvious
    to put a skill). Returns the folder, or None when not provisioned."""
    config_dir = Path(sandbox_root) / str(user_id) / "config"
    if not config_dir.is_dir():
        return None
    root = _skills_dir(sandbox_root, user_id)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        if sandbox is None:
            raise
        run_root(sandbox, user_id, f"mkdir -p {shlex.quote(SANDBOX_DIR)}")
        if not root.is_dir():
            raise
    return root


def run_root(sandbox, user_id, cmd, stdin=None):
    """Run one command through the sandbox container's root identity."""
    try:
        res = sandbox.run(user_id, cmd, stdin=stdin)
    except Exception as exc:  # noqa: BLE001 - surface a skill write error
        raise OSError(f"sandbox write failed: {exc}") from exc
    rc = res.get("rc") if isinstance(res, dict) else None
    if rc not in (0, None):
        detail = res.get("err") or res.get("out") or ""
        raise OSError(f"sandbox write failed (rc={rc}): {str(detail).strip()[:200]}")
    return res


def files(sandbox_root, user_id, skill_id):
    """The skill's files relative to its folder (SKILL.md first), without
    caches and hidden files; [] when there is no such skill."""
    d = _skills_dir(sandbox_root, user_id) / skill_id
    if not valid_id(skill_id) or not d.is_dir():
        return []
    rel = sorted(str(p.relative_to(d)) for p in d.rglob("*")
                 if p.is_file() and not _SKIP_FILES.search(str(p.relative_to(d))))
    return sorted(rel, key=lambda r: r != "SKILL.md")


def scan(sandbox_root, user_id):
    """Return [{skill_id, description, path}] for every SKILL.md on
    disk. gh #46: the DIRECTORY name is the skill's identity -- the
    path is the source of truth -- and the path is config-relative
    like the POST route's convention."""
    out = []
    root = _skills_dir(sandbox_root, user_id)
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        md = d / "SKILL.md"
        if not md.is_file():
            continue
        meta, _ = _front_matter(md.read_text(errors="replace"))
        out.append({"skill_id": d.name,
                    "description": meta.get("description", ""),
                    "path": f".troubadour/skills/{d.name}/SKILL.md"})
    return out


def load_skill(sandbox_root, user_id, skill_id):
    """Body text after front matter; '' when absent."""
    if not valid_id(skill_id):
        return ""
    md = _skills_dir(sandbox_root, user_id) / skill_id / "SKILL.md"
    if not md.is_file():
        return ""
    _, body = _front_matter(md.read_text(errors="replace"))
    return body


def write_skill(sandbox_root, user_id, skill_id, description, body, sandbox=None):
    """Create or replace a skill's SKILL.md; the folder's other files stay.
    The description is flattened to one line (it sits in front matter, and a
    newline would smuggle keys). Raises ValueError on a bad id or an empty
    description or body; returns the folder as the agent sees it. When the
    host server UID cannot write a container-created path, the write falls
    back to the sandbox container's root identity when ``sandbox`` is given."""
    if skill_id == builtin_audio.SKILL_ID:
        raise ValueError("built-in audio guidance is read-only")
    if not valid_id(skill_id):
        raise ValueError("skill id: letters, digits, - and _ only (up to 64), "
                         "e.g. image-generation")
    desc = " ".join(str(description or "").split())[:1024]
    text = str(body or "").strip()
    if not desc:
        raise ValueError("give a description: one line saying when to use the skill")
    if not text:
        raise ValueError("give the skill's instructions")
    root = _skills_dir(sandbox_root, user_id).resolve()
    d = (root / skill_id).resolve()
    if d.parent != root or d.name != skill_id or (d / "SKILL.md").is_symlink():
        raise ValueError("skill files must stay in their own folder")
    content = f"---\nname: {skill_id}\ndescription: {desc}\n---\n{text}\n"
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(content)
    except PermissionError:
        if sandbox is None:
            raise
        container_folder = f"{SANDBOX_DIR}/{skill_id}"
        run_root(sandbox, user_id,
                 f"mkdir -p {shlex.quote(container_folder)} && "
                 f"cat > {shlex.quote(container_folder + '/SKILL.md')}",
                 stdin=content)
    return folder(skill_id)


def sync(store, sandbox_root, user_id, sandbox=None):
    """gh #46: refresh the DB view from the filesystem: identity and
    description come from disk, the DB keeps only ``enabled``, and
    vanished directories drop their rows (all of them when the folder is
    empty). A missing sandbox volume means the sandbox is not provisioned --
    not evidence of deletion -- so nothing is dropped."""
    if ensure_root(sandbox_root, user_id, sandbox=sandbox) is None:
        return []
    found = scan(sandbox_root, user_id)
    store.skills_sync(user_id, found)
    return found


# -- the agent's skill tools (gh #10) ---------------------------------------

def _fn(name, desc, props=None, required=None):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props or {},
                       "required": required or []}}}


_P = {"type": "string"}
#: Characters of a skill's instructions skill.read returns; the rest is
#: announced, never dropped silently (gh #46).
READ_CAP = 32768
SCHEMAS = [
    _fn("skill.list", "List every skill: id, description, whether the owner "
        "has it on or off, its folder and files. Skills live in "
        f"{SANDBOX_DIR}/<id>/."),
    _fn("skill.read", "Load a skill: its instructions (SKILL.md) and the "
        "files in its folder. Read the matching skill before a task it covers.",
        {"skill_id": _P}, ["skill_id"]),
    _fn("skill.write", "Create or update a skill: its SKILL.md in "
        f"{SANDBOX_DIR}/<skill_id>/ with your description (one line: when "
        "to use it) and instructions. Put the scripts and files it needs in "
        "that same folder (fs.write or the shell); keep that folder the only "
        "copy. Other files in the folder are kept.",
        {"skill_id": _P, "description": _P, "instructions": _P},
        ["skill_id", "description", "instructions"]),
]
NAMES = {s["function"]["name"] for s in SCHEMAS}
CLASSES = {"skill.list": "read", "skill.read": "read", "skill.write": "write"}


def list_for_api(store, sandbox_root, user_id):
    """Return user skills plus built-in offline skills for GET /api/skills (#81)."""
    sync(store, sandbox_root, user_id)
    builtin_row = {
        "skill_id": builtin_docs.SKILL_ID,
        "description": builtin_docs.SKILL_DESCRIPTION,
        "path": "built-in",
        "enabled": True,
        "builtin": True,
    }
    return [builtin_row, _audio_row(), *store.skills_all(user_id)]


def _audio_row():
    return {"skill_id": builtin_audio.SKILL_ID, "description": builtin_audio.SKILL_DESCRIPTION,
            "path": "built-in", "enabled": True, "builtin": True}


def get_for_api(store, sandbox_root, user_id, skill_id):
    """Return one skill (built-in or user) with body for GET /api/skills/{id}."""
    if skill_id == builtin_audio.SKILL_ID:
        return {**_audio_row(), "body": builtin_audio.BODY}
    if skill_id == builtin_docs.SKILL_ID:
        return {
            "skill_id": builtin_docs.SKILL_ID,
            "description": builtin_docs.SKILL_DESCRIPTION,
            "path": "built-in",
            "enabled": True,
            "builtin": True,
            "body": builtin_docs.skill_body(store, user_id),
        }
    sync(store, sandbox_root, user_id)
    row = next((r for r in store.skills_all(user_id)
                if r["skill_id"] == skill_id), None)
    if row is None:
        return None
    row["body"] = load_skill(sandbox_root, user_id, skill_id)
    return row


def execute(name, a, store, sandbox_root, user_id, sandbox=None):
    """Run skill.list / skill.read / skill.write; returns (ok, output-text)."""
    found = sync(store, sandbox_root, user_id, sandbox=sandbox)
    rows = {r["skill_id"]: r for r in store.skills_all(user_id)} if found else {}
    builtin_line = (
        f"- {builtin_docs.SKILL_ID} [BUILT-IN]: {builtin_docs.SKILL_DESCRIPTION}\n"
        f"  built-in offline skill (use skill.read('{builtin_docs.SKILL_ID}') or {builtin_docs.TOOL_NAME})"
    )
    builtin_line += f"\n- {builtin_audio.SKILL_ID} [BUILT-IN]: {builtin_audio.SKILL_DESCRIPTION}"
    if name == "skill.list":
        if not rows:
            return True, (
                f"{builtin_line}\n\n"
                f"User skills: no skills yet. Make one with skill.write; it lives in "
                f"{SANDBOX_DIR}/<id>/ (SKILL.md plus any scripts)."
            )
        out = [builtin_line]
        for sid, r in rows.items():
            state = "" if r["enabled"] else " [OFF: turned off by the owner in Settings]"
            out.append(f"- {sid}: {r['description'] or '(no description)'}{state}\n"
                       f"  {folder(sid)} files: "
                       + ", ".join(files(sandbox_root, user_id, sid)))
        return True, "\n".join(out)
    sid = str(a.get("skill_id") or "").strip()
    if name == "skill.read":
        if sid == builtin_audio.SKILL_ID:
            return True, builtin_audio.BODY
        if sid == builtin_docs.SKILL_ID:
            return True, builtin_docs.skill_body(store, user_id)
        if sid not in rows:
            have = ", ".join([builtin_docs.SKILL_ID, builtin_audio.SKILL_ID, *rows])
            return False, (f"no skill {sid!r} in {SANDBOX_DIR}/ (skills here: {have}). "
                           "skill.list shows them all; skill.write makes one.")
        if not rows[sid]["enabled"]:
            return False, (f"skill {sid!r} is turned off by the owner in Settings, so it "
                           "is not to be used; ask them if you need it on.")
        body = load_skill(sandbox_root, user_id, sid)
        if len(body) > READ_CAP:
            body = body[:READ_CAP] + "\n[skill instructions truncated]"
        return True, (f"skill {sid} — folder {folder(sid)}\nfiles: "
                      + ", ".join(files(sandbox_root, user_id, sid)) + "\n\n" + body)
    if sid == builtin_docs.SKILL_ID:
        return False, f"{builtin_docs.SKILL_ID!r} is a built-in read-only skill and cannot be overwritten."
    try:
        where = write_skill(sandbox_root, user_id, sid, a.get("description"),
                            a.get("instructions"), sandbox=sandbox)
    except ValueError as exc:
        return False, str(exc)
    except OSError as exc:
        return False, f"could not write the skill: {exc}"
    sync(store, sandbox_root, user_id, sandbox=sandbox)
    state = "" if rows.get(sid, {"enabled": True})["enabled"] else (
        " It is turned off by the owner in Settings, so it stays off.")
    return True, (f"{'updated' if sid in rows else 'created'} skill {sid}: {where}SKILL.md."
                  f" Put its scripts and files in {where}.{state}")
