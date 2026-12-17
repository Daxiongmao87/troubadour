set -u
E=/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/evidence
D=/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170
TITLE="$(cat $D/pr-title.txt)"
N_BEFORE=$(grep -cE '^ *(`{3,}|~{3,})' $E/pr-body-published-before-check1.md)
N_AFTER=$(grep -cE '^ *(`{3,}|~{3,})' $D/pr-description.md)
python3 - "$E/pr-body-published-before-check1.md" "$TITLE" /tmp/event_published.json <<'PY'
import json, sys
json.dump({"pull_request": {"title": sys.argv[2], "body": open(sys.argv[1]).read()}}, open(sys.argv[3], "w"))
PY
{
echo "Point check-1: the required 'PR evidence' check (run 49923778341, job 153869080164) on PR #562, head 8b7c17f."
echo "Job step: python3 -I scripts/check_pr_evidence.py --event \"\$GITHUB_EVENT_PATH\""
echo "Head:   $(git log -1 --oneline)"
echo "Title:  $TITLE"
echo "Why:    the published body has no pr-evidence manifest (its only fence is the sh operator"
echo "        block), so sections() raised 'expected a single fenced manifest'."
echo
echo "== 0. The body GitHub actually served for PR #562 (GET /repos/Daxiongmao87/troubadour/pulls/562 -> .body),"
echo "      wrapped in an event payload and read by the checker exactly as the workflow runs it"
python3 -I scripts/check_pr_evidence.py --event /tmp/event_published.json; echo "exit=$?  <- the failing check, reproduced"
echo "      fence lines in that body: $N_BEFORE  (the sh block: open + close; no pr-evidence manifest)"
echo "      fence lines in the body to publish: $N_AFTER  (pr-evidence open + close, sh open + close)"
echo
echo "== 1. The description file before this round's edit (--body/--title form)"
python3 -I scripts/check_pr_evidence.py --body "$D/pr-description.pre-check1.bak" --title "$TITLE"; echo "exit=$?"
echo
echo "== 2. After restoring the ## PR evidence section: --body/--title"
python3 -I scripts/check_pr_evidence.py --body "$D/pr-description.md" --title "$TITLE"; echo "exit=$?"
echo
echo "== 3. The same body through --event, i.e. the workflow's own invocation (pr-event-check1.json)"
python3 -I scripts/check_pr_evidence.py --event "$E/pr-event-check1.json"; echo "exit=$?"
echo
echo "== 4. Negative control: the same body with the fence renamed to a json info string"
sed 's/^```pr-evidence$/```json/' "$D/pr-description.md" > /tmp/body_no_fence.md
python3 -I scripts/check_pr_evidence.py --body /tmp/body_no_fence.md --title "$TITLE"; echo "exit=$?"
echo
echo "== 5. Negative control: one evidence field removed from the block"
python3 - "$D/pr-description.md" /tmp/body_missing_field.md <<'PY'
import json, re, sys
body = open(sys.argv[1]).read()
m = re.search(r"```pr-evidence\n.*?\n```", body, re.S)
data = json.loads(m.group(0)[len("```pr-evidence\n"):-3])
del data["red_before_green"]
open(sys.argv[2], "w").write(body.replace(m.group(0), "```pr-evidence\n" + json.dumps(data, indent=2) + "\n```"))
PY
python3 -I scripts/check_pr_evidence.py --body /tmp/body_missing_field.md --title "$TITLE"; echo "exit=$?"
echo
echo "== 6. The composed title (the 'conventional title' check reads only the title)"
python3 scripts/pr_title.py --issue 170 --base origin/main --json | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['title'], '| parses:', d['parses'])"
echo
echo "== 7. The checker's own contract suite and the neighbouring static gates"
/tmp/tbv/bin/python tests/test_pr_evidence.py | tail -2; echo "test_pr_evidence exit=${PIPESTATUS[0]}"
/tmp/tbv/bin/python tests/test_commit_subject.py >/dev/null 2>&1; echo "test_commit_subject exit=$?"
echo
echo "== 8. Repository state: this round changed no tracked file (the fix is the pull-request body)"
git status --short --branch
}
