#!/usr/bin/env bash
# Round 3 answer to point check-1 (PR #562, job 153869080164).
# Replays the exact command the `PR evidence` job runs:
#   python3 -I scripts/check_pr_evidence.py --event "$GITHUB_EVENT_PATH"
# on (a) the body the failing job read, (b) the body GitHub serves for #562 now,
# (c) negative controls, (d) the body Work-O-Tron publishes after this round.
set -u
REPO=/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170
JOBS=/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170
OUT=${1:-/tmp/c3/pr-evidence-recheck-check3.log}
mkdir -p "$(dirname "$OUT")"
cd "$REPO" || exit 1
exec > "$OUT" 2>&1

echo "fetched: $(date -u +%FT%TZ)   head under review: $(git rev-parse --short HEAD)"
curl -sS https://api.github.com/repos/Daxiongmao87/troubadour/pulls/562 -o /tmp/c3/pr562-live.json

python3 - <<'PY'
import json
pr = json.load(open('/tmp/c3/pr562-live.json'))
event = {"action": "edited", "number": 562,
         "pull_request": {"title": pr["title"], "body": pr["body"],
                          "head": {"sha": pr["head"]["sha"]},
                          "base": {"ref": pr["base"]["ref"]}}}
json.dump(event, open('/tmp/c3/pr-event-live-check3.json', 'w'))
open('/tmp/c3/pr-body-live-check3.md', 'w').write(pr["body"])
old = open('/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/evidence/pr-body-published-before-check1.md').read()
event_old = dict(event, action="synchronize")
event_old["pull_request"] = dict(event["pull_request"], body=old)
json.dump(event_old, open('/tmp/c3/pr-event-failing-check3.json', 'w'))
print("PR #562 title      :", pr["title"])
print("PR #562 head       :", pr["head"]["sha"])
print("PR #562 updated_at :", pr["updated_at"])
print("live body length   :", len(pr["body"]), "pr-evidence fences:", pr["body"].count("```pr-evidence"))
print("22:43Z body length :", len(old), "pr-evidence fences:", old.count("```pr-evidence"))
PY

echo
echo "== 1. the body the linked job read (run 49923778341 / job 153869080164, 22:43Z) - the CI failure"
python3 -I scripts/check_pr_evidence.py --event /tmp/c3/pr-event-failing-check3.json; echo "exit=$?"
echo
echo "== 2. the body GitHub serves for #562 now, same title, same command"
python3 -I scripts/check_pr_evidence.py --event /tmp/c3/pr-event-live-check3.json; echo "exit=$?"
echo
echo "== 3. negative controls on the live body (so the exit 0 above is not accidental)"
sed 's/^```pr-evidence/```json/' /tmp/c3/pr-body-live-check3.md > /tmp/c3/neg-fence-check3.md
python3 -I scripts/check_pr_evidence.py --body /tmp/c3/neg-fence-check3.md --title "$(cat "$JOBS/pr-title.txt")"; echo "  fence renamed to json -> exit=$?"
python3 - <<'PY' > /tmp/c3/neg-field-check3.md
import json
body = open('/tmp/c3/pr-body-live-check3.md').read()
i = body.index('```pr-evidence'); j = body.index('```', i + 15)
data = json.loads(body[i + 15:j]); data.pop('red_before_green')
print(body[:i] + '```pr-evidence\n' + json.dumps(data, indent=2) + '\n```' + body[j + 3:], end='')
PY
python3 -I scripts/check_pr_evidence.py --body /tmp/c3/neg-field-check3.md --title "$(cat "$JOBS/pr-title.txt")"; echo "  one evidence field removed -> exit=$?"
sed 's/^fix(extensions): fixed\|//' "$JOBS/pr-title.txt" > /dev/null
python3 - "$JOBS" <<'PYT' > /tmp/c3/title-check3.txt
import sys, pathlib
print(pathlib.Path(sys.argv[1], 'pr-title.txt').read_text().strip().replace('fix(extensions):', 'fix(extensions)'))
PYT
python3 -I scripts/check_pr_evidence.py --body /tmp/c3/pr-body-live-check3.md --title "$(cat /tmp/c3/title-check3.txt)"; echo "  title with a malformed prefix -> exit=$?"
echo
echo "== 4. which rule the 22:43Z body broke (sections() raises; main() catches ValueError -> exit 1)"
python3 - <<'PY'
import json, importlib.util
spec = importlib.util.spec_from_file_location('cpe', 'scripts/check_pr_evidence.py')
cpe = importlib.util.module_from_spec(spec); spec.loader.exec_module(cpe)
title = open('/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/pr-title.txt').read().strip()
live = json.load(open('/tmp/c3/pr562-live.json'))["body"]
old = open('/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/evidence/pr-body-published-before-check1.md').read()
print("title:", title, "| conventional(title):", bool(cpe.conventional(title)))
for name, body in (("live body", live), ("22:43Z body", old)):
    try:
        r = f"validate(): {cpe.validate(title, body)}"
    except Exception as exc:
        r = f"validate(): {type(exc).__name__}: {exc} (main() catches it -> exit 1)"
    print(f"validate(title, {name}): {r}")
for name, body in (("body at 22:43Z", old), ("live body", live)):
    try:
        data, _ = cpe.sections(body)
        r = f"sections(): ok, {len(data)} keys"
    except Exception as exc:
        r = f"sections(): {type(exc).__name__}: {exc}"
    print(f"  {name}: pr-evidence fences={body.count('```pr-evidence')} -> {r}")
PY
echo
echo "== 5. the body Work-O-Tron publishes after this round (jobs/.../170/pr-description.md)"
python3 -I scripts/check_pr_evidence.py --body "$JOBS/pr-description.md" --title "$(cat "$JOBS/pr-title.txt")"; echo "exit=$?"
echo
echo "== 6. this round's edit: what changed against the body GitHub serves, and does it still pass?"
python3 - <<'PY'
import json, difflib
live = json.load(open('/tmp/c3/pr562-live.json'))["body"]
local = open('/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/pr-description.md').read()
print("live == local pr-description.md:", live == local, "| live chars:", len(live), "| local chars:", len(local))
if live != local:
    diff = [l for l in difflib.unified_diff(live.splitlines(), local.splitlines(), lineterm="")
            if l[:1] in "+-" and l[1:2] not in "+-"]
    print(f"changed lines: {len(diff)} - every one of them outside the fenced manifest:")
    import re as _re
    def fence(text):
        m = _re.search(r"```pr-evidence\n(.*?)\n```", text, _re.S)
        return json.dumps(json.loads(m.group(1)), sort_keys=True)
    print("the fenced manifest itself is unchanged:", fence(live) == fence(local))
    for l in diff:
        print("   ", l[:110])
PY
python3 -I scripts/check_pr_evidence.py --body "$JOBS/pr-description.md" --title "$(cat "$JOBS/pr-title.txt")"; echo "  the body Work-O-Tron publishes next -> exit=$?"
echo
echo "== 7. the exact CI command shape for the body Work-O-Tron publishes after this round"
python3 - <<'PY'
import json
pr = json.load(open('/tmp/c3/pr562-live.json'))
body = open('/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/pr-description.md').read()
event = {"action": "edited", "number": 562,
         "pull_request": {"title": pr["title"], "body": body,
                          "head": {"sha": pr["head"]["sha"]}, "base": {"ref": pr["base"]["ref"]}}}
json.dump(event, open('/tmp/c3/pr-event-nextpublish-check3.json', 'w'))
print("pr-evidence fences in that body:", body.count("```pr-evidence"))
PY
python3 -I scripts/check_pr_evidence.py --event /tmp/c3/pr-event-nextpublish-check3.json; echo "exit=$?"
