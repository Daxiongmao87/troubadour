"""gh #10: the agent can find, list, read and write its skills.

Live, 2026-11-30: asked to build an image-generation skill, the agent looked in
~/.config/skills, ran `find / -name skills`, then read Troubadour's own source
over SSH to learn where a skill goes; the folder did not exist; it could not
list what existed; read_skill said only "skill not found"; it kept a second
copy in the workspace. And a skill the owner turned off still loaded by id.

Expected values, written before running:

 1. sync on a provisioned sandbox (its config volume exists) creates the skills
    folder; an unprovisioned one is left alone (nothing created, nothing dropped)
 2. skill.list with no skills says so and names the folder and skill.write
 3. skill.write creates <id>/SKILL.md with front matter name + one-line
    description and the instructions; the result names the folder for scripts;
    it is in the catalog after
 4. skill.write keeps the folder's other files (scripts) and updates the
    description; a bad id, an empty description and empty instructions are
    refused with the reason; a newline in the description cannot add keys
 5. skill.list shows every skill with its folder and files (no __pycache__,
    no hidden files), and marks one the owner turned off
 6. skill.read returns the folder, the files and the instructions
 7. skill.read of a missing id names the skills that exist; of a disabled
    skill refuses, saying the owner turned it off
 8. tool classes: list and read are read, write is write (approval card)
 9. the system prompt says where skills live and names the three tools, with
    or without skills in the catalog; read_skill is gone

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. Temp sandbox root
and DB; no server, no LLM.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["TROUBADOUR_ENV_FILE"] = ""
from agentcore import prompts, skills, tools  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


check("reject trailing newline in skill ID", not skills.valid_id("ok-id\n"))
tmp = Path(tempfile.mkdtemp(prefix="tbsk-"))
sand = tmp / "sand"
store = Store(str(tmp / "d.db"))
uid = store.create_user("sk@e.dev", "pass-123")
other = store.create_user("sk2@e.dev", "pass-123")
cfg = {"sandbox_root": str(sand)}
root = sand / str(uid) / "config" / ".troubadour" / "skills"


def run(name, args=None):
    return tools.execute(uid, name, args or {}, store, None, cfg, 1)


# 1
skills.sync(store, str(sand), other)
unprov = not (sand / str(other)).exists()
(sand / str(uid) / "config").mkdir(parents=True)
skills.sync(store, str(sand), uid)
check("1. a provisioned sandbox gets the skills folder; an unprovisioned one is untouched",
      root.is_dir() and unprov)

# Neither a linked folder nor a linked document may redirect the host write.
if os.name == "posix":
    target = tmp / "outside"
    target.mkdir()
    linked = root / "linked"
    for link, destination in ((linked, target), (linked / "SKILL.md", target / "file")):
        link.symlink_to(destination)
        try:
            skills.write_skill(str(sand), uid, "linked", "test", "instructions")
        except ValueError:
            check("skill write rejects " + link.name, not list(target.iterdir()))
        else:
            check("skill write rejects " + link.name, False)
        finally:
            link.unlink()
        linked.mkdir(exist_ok=True)
    linked.rmdir()

# 2
ok, out = run("skill.list")
check("2. no skills: says so, names the folder and skill.write",
      ok and "no skills yet" in out and skills.SANDBOX_DIR in out and "skill.write" in out, out)

# 3
ok, out = run("skill.write", {"skill_id": "image-generation",
                              "description": "Make or edit images on the fleet ComfyUI",
                              "instructions": "# Image generation\nRun scripts/comfy_gen.py t2i."})
md = root / "image-generation" / "SKILL.md"
text = md.read_text() if md.is_file() else ""
check("3. skill.write creates SKILL.md with front matter; names the folder; in the catalog",
      ok and text.startswith("---\nname: image-generation\ndescription: Make or edit images")
      and "Run scripts/comfy_gen.py" in text
      and f"{skills.SANDBOX_DIR}/image-generation/" in out
      and [s["skill_id"] for s in store.skills_list(uid)] == ["image-generation"], out)

# 4
(root / "image-generation" / "scripts").mkdir()
(root / "image-generation" / "scripts" / "comfy_gen.py").write_text("print('x')\n")
(root / "image-generation" / "scripts" / "__pycache__").mkdir()
(root / "image-generation" / "scripts" / "__pycache__" / "comfy_gen.cpython-311.pyc").write_bytes(b"\0")
(root / "image-generation" / ".hidden").write_text("x")
ok_u, out_u = run("skill.write", {"skill_id": "image-generation",
                                  "description": "Images on ComfyUI\nowner: evil\n---",
                                  "instructions": "v2"})
text = md.read_text()
fm = text.split("---")[1]
bad = [run("skill.write", {"skill_id": sid, "description": d, "instructions": b})
       for sid, d, b in (("../x", "d", "b"), ("has.dot", "d", "b"), ("ok-id", "", "b"), ("ok-id", "d", "  "))]
check("4. update keeps scripts, flattens the description (no smuggled keys); bad id/empty refused",
      ok_u and "updated skill image-generation" in out_u
      and (root / "image-generation" / "scripts" / "comfy_gen.py").is_file()
      and {ln.split(":")[0] for ln in fm.splitlines() if ln.strip()} == {"name", "description"}
      and text.rstrip().endswith("v2")
      and all(not ok for ok, _ in bad) and "letters, digits" in bad[0][1]
      and "description" in bad[2][1] and "instructions" in bad[3][1],
      f"{out_u} | {[o for _, o in bad]}")

# 5
skills.write_skill(str(sand), uid, "old-thing", "An old skill", "body")
skills.sync(store, str(sand), uid)
store.skills_set_enabled(uid, "old-thing", False)
ok, out = run("skill.list")
check("5. skill.list: every skill, folder and files (no caches, no hidden), off marked",
      ok and "- image-generation: Images on ComfyUI" in out
      and f"{skills.SANDBOX_DIR}/image-generation/ files: SKILL.md, scripts/comfy_gen.py" in out
      and "__pycache__" not in out and ".hidden" not in out
      and "- old-thing: An old skill [OFF: turned off by the owner" in out, out)

# 6
ok, out = run("skill.read", {"skill_id": "image-generation"})
check("6. skill.read returns folder, files and the instructions",
      ok and out.startswith(f"skill image-generation — folder {skills.SANDBOX_DIR}/image-generation/")
      and "files: SKILL.md, scripts/comfy_gen.py" in out and out.rstrip().endswith("v2"), out)

# 7
ok_m, out_m = run("skill.read", {"skill_id": "image-gen"})
ok_d, out_d = run("skill.read", {"skill_id": "old-thing"})
check("7. a miss names what exists; a disabled skill is refused as the owner's choice",
      not ok_m and "image-generation" in out_m and "old-thing" in out_m and "skill.list" in out_m
      and not ok_d and "turned off by the owner" in out_d, f"{out_m} | {out_d}")

# 8
check("8. list/read are read-class, write asks (write-class)",
      tools.TOOL_CLASS["skill.list"] == tools.TOOL_CLASS["skill.read"] == "read"
      and tools.TOOL_CLASS["skill.write"] == "write" and "read_skill" not in tools.TOOL_CLASS)

# 9
p_with = prompts.system(uid, store)
store2 = Store(str(tmp / "e.db"))
u2 = store2.create_user("sk3@e.dev", "pass-123")
p_without = prompts.system(u2, store2)
names = {s["function"]["name"] for s in tools.TOOL_SCHEMAS}
check("9. the prompt says where skills live and names the tools, catalog or not; read_skill is gone",
      all(skills.SANDBOX_DIR in p and "skill.read" in p and "skill.list" in p and "skill.write" in p
          for p in (p_with, p_without))
      and "- image-generation: Images on ComfyUI" in p_with and "old-thing" not in p_with
      and "read_skill" not in p_with and "read_skill" not in names)

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
