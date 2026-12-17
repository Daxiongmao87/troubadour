set -u
REPO=/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170
JOB=/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170
cd "$REPO" || exit 1

hdr() { printf '\n== %s\n' "$*"; }

echo "# [check-1] the \`PR evidence\` job of run 50006739812 / job 154145989422 - reproduced,"
echo "# diagnosed and confirmed green. What CI runs is:"
echo "#   python3 -I scripts/check_pr_evidence.py --event \"\$GITHUB_EVENT_PATH\""
echo "# (.github/workflows/pr-title.yml, job \`evidence\`, on pull_request opened/edited/"
echo "#  synchronize/reopened). Generated $(date -u +%Y-%m-%dT%H:%M:%SZ)."

hdr "1. the body that job read (PR #564 as published 08:06 UTC), kept as evidence/published-body-check9.md"
echo "   it holds no fenced pr-evidence manifest at all:"
grep -c '^```' "$JOB/evidence/published-body-check9.md" | sed 's/^/   fence lines: /'
python3 - "$JOB/evidence/published-body-check9.md" <<'PY'
import json, sys
sys.path.insert(0, "scripts")
import importlib.util
spec = importlib.util.spec_from_file_location("cpe", "scripts/check_pr_evidence.py")
cpe = importlib.util.module_from_spec(spec); spec.loader.exec_module(cpe)
body = open(sys.argv[1], encoding="utf-8").read()
title = "fix(extensions): hold the record and the removal to what the worker asked"
try:
    cpe.sections(body)
except Exception as exc:
    print(f"   sections(body) -> {type(exc).__name__}: {exc}")
print("   conventional(title) -> matched", cpe.conventional(title).group(1),
      "(so the title was never the cause)")
try:
    print("   validate(title, body) ->", cpe.validate(title, body),
          "  <- main() swallows the ValueError into False, prints the one-line"
          " refusal and exits 1")
except ValueError as exc:
    print("   validate(title, body) lets", type(exc).__name__, "out;",
          "main() catches it, prints the one-line refusal and exits 1")
json.dump({"pull_request": {"title": title, "body": body}},
          open("/tmp/w/event-red.json", "w"))
PY
echo "   \$ python3 -I scripts/check_pr_evidence.py --event /tmp/w/event-red.json"
python3 -I scripts/check_pr_evidence.py --event /tmp/w/event-red.json
echo "   exit=$?"

hdr "2. the body published now (PR #564 through the GitHub API)"
echo "   fetched at $(date -u '+%Y-%m-%dT%H:%M:%SZ')"
echo "   the body published at 09:16 UTC is byte-identical to the description file"
echo "   Work-O-Tron published it from (pr-description.pre-publish-check1.bak):"
cmp -s /tmp/published-body.md "$JOB/pr-description.pre-publish-check1.bak" && echo "     identical" || echo "     DIFFERS"
md5sum /tmp/published-body.md "$JOB/pr-description.pre-publish-check1.bak" | sed "s/^/     /"
echo "   (pr-description.md differs from it only by the two lines this round added"
echo "    to the body, and passes the same check - see step 4)"
echo -n "   fenced pr-evidence manifests in it: "
python3 - /tmp/published-body.md <<'PY'
import re, sys
print(len(re.findall(r"(?m)^ {0,3}(`{3,}|~{3,})pr-evidence", open(sys.argv[1], encoding="utf-8").read())))
PY
python3 - <<'PY'
import json
d = json.load(open("/tmp/pr564.json"))
print("   title:", d["title"])
print("   head:", d["head"]["sha"][:7], "state:", d["state"], "updated_at:", d["updated_at"])
json.dump({"pull_request": {"title": d["title"], "body": d["body"]}}, open("/tmp/w/event-green.json", "w"))
PY
echo "   \$ python3 -I scripts/check_pr_evidence.py --event /tmp/w/event-green.json"
python3 -I scripts/check_pr_evidence.py --event /tmp/w/event-green.json
echo "   exit=$?"

hdr "3. the same checker as origin/main runs it (the PR merge commit carries main's copy)"
git show origin/main:scripts/check_pr_evidence.py > /tmp/w/check-from-main.py
md5sum scripts/check_pr_evidence.py /tmp/w/check-from-main.py | sed 's/^/   /'
echo "   \$ python3 -I /tmp/w/check-from-main.py --event /tmp/w/event-green.json"
python3 -I /tmp/w/check-from-main.py --event /tmp/w/event-green.json
echo "   exit=$?"

hdr "4. this round's description file, with both title forms"
echo "   \$ python3 -I scripts/check_pr_evidence.py --body <pr-description.md> --title \"$(cat "$JOB/pr-title.txt")\""
python3 -I scripts/check_pr_evidence.py --body "$JOB/pr-description.md" --title "$(cat "$JOB/pr-title.txt")"; echo "   exit=$?"
echo "   \$ ... --title 'fix(extensions): hold the record and the removal to what the worker asked'"
python3 -I scripts/check_pr_evidence.py --body "$JOB/pr-description.md" --title 'fix(extensions): hold the record and the removal to what the worker asked'; echo "   exit=$?"

hdr "5. the checker's own contract suite (CONTRIBUTING.md, 'PR evidence')"
python3 tests/test_pr_evidence.py > /tmp/w/pe.txt 2>&1; rc=$?
echo "   \$ python3 tests/test_pr_evidence.py -> exit=$rc  PASS=$(grep -c '^PASS' /tmp/w/pe.txt)  FAIL=$(grep -c '^FAIL' /tmp/w/pe.txt)"

hdr "6. the commit subjects on origin/main..HEAD, through the same script's --commit-message mode"
git log --format=%s origin/main..HEAD | while IFS= read -r s; do
  printf '%s\n' "$s" > /tmp/w/subject.txt
  out=$(python3 -I scripts/check_pr_evidence.py --commit-message /tmp/w/subject.txt); rc=$?
  printf '   %-70s exit=%s %s\n' "${s:0:70}" "$rc" "$out"
done

hdr "7. the worktree is untouched by this round"
git status --porcelain | sed 's/^/   /'; echo "   (empty above = clean)"
git log --oneline -1 | sed 's/^/   HEAD /'
