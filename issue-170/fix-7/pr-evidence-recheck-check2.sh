#!/usr/bin/env bash
# Replays this round's answer to point check-1 (PR #562, job 153869080164).
# Reads the live PR body from GitHub and runs the same command the `PR evidence`
# job runs: python3 -I scripts/check_pr_evidence.py --event "$GITHUB_EVENT_PATH".
set -u
REPO=/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170
JOBS=/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170
OUT=${1:-/tmp/c2/pr-evidence-recheck-check2.log}
cd "$REPO" || exit 1
exec > "$OUT" 2>&1

curl -sS https://api.github.com/repos/Daxiongmao87/troubadour/pulls/562 -o /tmp/pr562-live.json

python3 - <<'PY'
import json
pr = json.load(open('/tmp/pr562-live.json'))
event = {"action": "edited", "number": 562,
         "pull_request": {"title": pr["title"], "body": pr["body"],
                          "head": {"sha": pr["head"]["sha"]},
                          "base": {"ref": pr["base"]["ref"]}}}
json.dump(event, open('/tmp/c2/pr-event-live-check2.json', 'w'))
old = open('/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/evidence/pr-body-published-before-check1.md').read()
event_old = dict(event, action="synchronize")
event_old["pull_request"] = dict(event["pull_request"], body=old)
json.dump(event_old, open('/tmp/c2/pr-event-failing-check2.json', 'w'))
print("PR #562 title      :", pr["title"])
print("PR #562 head       :", pr["head"]["sha"])
print("PR #562 updated_at :", pr["updated_at"])
print("live body length   :", len(pr["body"]), "pr-evidence fences:", pr["body"].count("```pr-evidence"))
print("22:43 body length  :", len(old), "pr-evidence fences:", old.count("```pr-evidence"))
PY

echo
echo "== 1. the body the failing job read (run 49923778341 / job 153869080164, 2026-12-16T22:43Z)"
python3 -I scripts/check_pr_evidence.py --event /tmp/c2/pr-event-failing-check2.json; echo "exit=$?"
echo
echo "== 2. the body GitHub serves for #562 now, same title, same command"
python3 -I scripts/check_pr_evidence.py --event /tmp/c2/pr-event-live-check2.json; echo "exit=$?"
echo
echo "== 3. negative controls on the live body (so exit 0 above is not accidental)"
sed 's/^```pr-evidence/```json/' "$JOBS/pr-description.md" > /tmp/c2/neg-fence-check2.md
python3 -I scripts/check_pr_evidence.py --body /tmp/c2/neg-fence-check2.md --title "$(cat "$JOBS/pr-title.txt")"; echo "  fence renamed to json -> exit=$?"
python3 - <<'PY' > /tmp/c2/neg-field-check2.md
import json, re
body = open('/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/pr-description.md').read()
i = body.index('```pr-evidence'); j = body.index('```', i + 15)
data = json.loads(body[i + 15:j]); data.pop('red_before_green')
print(body[:i] + '```pr-evidence\n' + json.dumps(data, indent=2) + '\n```' + body[j + 3:], end='')
PY
python3 -I scripts/check_pr_evidence.py --body /tmp/c2/neg-field-check2.md --title "$(cat "$JOBS/pr-title.txt")"; echo "  one evidence field removed -> exit=$?"

echo
echo "== 4. why the 22:43 body failed (sections() raises; main() catches ValueError -> exit 1)"
python3 - <<'PY'
import json, importlib.util
spec = importlib.util.spec_from_file_location('cpe', 'scripts/check_pr_evidence.py')
cpe = importlib.util.module_from_spec(spec); spec.loader.exec_module(cpe)
title = open('/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/pr-title.txt').read().strip()
live = json.load(open('/tmp/pr562-live.json'))["body"]
old = open('/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/evidence/pr-body-published-before-check1.md').read()
print("title:", title, "| conventional(title):", bool(cpe.conventional(title)))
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
