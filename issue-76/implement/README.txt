# commands behind this folder (run in /mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-76)

gate-1..5   python3 scripts/release_ci_gate.py --repo Daxiongmao87/troubadour --sha <sha> --known-failures <file>
            green:  f3f2be372d810a82abf6950d6289bde7c4977f44 (today's main)
            red:    9d1207be387b86b1d1f8a35448d9906b617a4d61 (a main commit whose CI and Security failed)
            v1.0.0: 3ee92b7979714b87c6de39ab202fa241785328ff (the tag the workflow tried to publish on 2026-12-02)
            none:   deadd0d0deadd0d0deadd0d0deadd0d0deadd0d0 (a commit that is not there)

step-6..8   the gate step of .github/workflows/release.yml, extracted and run with
            GITHUB_ACTIONS=true, GITHUB_STEP_SUMMARY=<file>, COMMIT=<sha>,
            REQUIRED_WORKFLOWS=CI,Security, KNOWN_FAILURES=<file>, as Actions would run it

step-10     the dry run step of the same workflow, run the same way, plus the same
            step with REQUIRED_WORKFLOWS=CI,Nope
