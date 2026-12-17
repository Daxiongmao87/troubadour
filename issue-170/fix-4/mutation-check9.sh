#!/bin/bash
# Each deliberate weakening of this change must be caught by the suite.
# Usage: bash mutation-check8.sh   (needs a clean working tree for the file it mutates)
set -u
VENV=/tmp/venv
F=server/extension_worker.py
cp $F /tmp/worker.pristine.py
mutate () {           # $1 = label, $2 = python snippet that rewrites $F
  cp /tmp/worker.pristine.py $F
  python3 - "$F" <<PY
from pathlib import Path
import sys
p = Path(sys.argv[1]); t = p.read_text()
$2
p.write_text(t)
PY
  $VENV/bin/python tests/test_extension_worker.py > /tmp/mut.log 2>&1
  echo "== $1: exit=$?"
  grep -m3 "^AssertionError" /tmp/mut.log | sed 's/^/   caught: /'
  grep -m1 -A2 "^AssertionError" /tmp/mut.log | tail -1 | sed 's/^/   detail: /'
}
mutate "A: _confirm does not check the unasked controls" \
'
t = t.replace("""        for field, what in _UNASKED:
            if host.get(field):
                refuse(what)
""", "")
'
mutate "B: removal is confirmed by the exit code alone (the old behaviour)" \
'
t = t.replace("if done.returncode != 0 and not self._gone():", "if done.returncode != 0:")
'
mutate "C: every removal is treated as confirmed" \
'
t = t.replace("        return listed.returncode == 0 and not listed.stdout.strip()", "        return True")
'
mutate "D: a daemon that cannot answer counts as gone" \
'
t = t.replace("        return listed.returncode == 0 and not listed.stdout.strip()", "        return not listed.stdout.strip()")
'
mutate "E: a container the daemon still lists counts as gone" \
'
t = t.replace("        return listed.returncode == 0 and not listed.stdout.strip()", "        return listed.returncode == 0")
'
cp /tmp/worker.pristine.py $F
$VENV/bin/python tests/test_extension_worker.py > /tmp/mut.log 2>&1
echo "== F: pristine file restored: exit=$? checks=$(grep -c '^PASS' /tmp/mut.log)"
