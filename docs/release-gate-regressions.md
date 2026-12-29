# Release gate regression checks for #76

The original review logs are unavailable. This record describes fresh tests
on the #208 branch. Each row changes one behavior in a disposable checkout,
runs `python3 tests/test_release_ci_gate_round5.py`, then restores the file.
All nine runs exited 1. The table identifies the failing assertions by subject.

| Change in scripts/ | Failure observed |
| --- | --- |
| release_gate_api.py, omit the empty proxy handler | Both the opener check and the dead-proxy control failed |
| release_gate_api.py, return accumulated items on repeated page IDs | The stalled-page check expected a refusal |
| release_gate_api.py, retain control and format characters in clean | The Cc/Cf check detected retained characters |
| release_gate_list.py, validate links without the repository argument's value | Both the validator and gate accepted a foreign link |
| release_gate_report.py, omit the unfinished-row suffix | Both the early blocker and missing-run cases lost the marker |
| release_ci_gate.py, omit the bad input annotation | The Actions error check failed |
| release_ci_gate.py, skip the unresolved-name branch | Lint failed to reject an unknown workflow |
| release_gate_api.py, send the test token without the Bearer prefix | Both token-variable header checks failed |
| release_gate_jobs.py, skip the flush at a second name | The parser lost the preceding job |

The workflow suite has a separate control. Replace the executed commit
argument with another variable and leave the correct argument on a shell
comment line. The old test passed all 60 checks. The updated suite failed
the tagged-commit assertion, then passed all 60 after restoring the argument.

The publish rehearsal uses a local stand-in for the GitHub CLI. It runs the
notes and publish blocks for stable and moved lightweight and annotated tags.
It does not verify the transfer of outputs between jobs on a hosted runner.

## Archive startup in the dry run and tag workflow (#153, #501)

After the shared build verifies the checksums and compares the archive with
the Git commit, the read-only dry run uses the server dependency environment
to run `scripts/release_smoke.py` against that archive. It executes the
packaged application, including on an untrusted pull request: a forked
`pull_request` run receives no secrets and a read-only `GITHUB_TOKEN` (the job
asks for `contents: read` only), and the child is started with an environment
the script builds itself - `HOME` and `PATH` point at the scratch state
directory and no runner secret is mapped into it - rather than `os.environ`.
The synthetic account password is generated once by the parent and handed to
both phases through that private environment; it is never written to disk.
Untrusted code therefore runs with no credential, on loopback, in a throwaway
directory, in a job that can write nothing.

Two fresh processes start on loopback with the same temporary database and
an empty executable search directory. Each asserts that `server.app`,
`server.config` and `server.deps` were imported from the extracted tree rather
than the checkout, checks the database, compares the home response with the
packaged page, fetches every local script and stylesheet that page names, walks
the packaged sign-in (`POST /api/login`, including the `HttpOnly` session
cookie), verifies the fresh session, requires the settings endpoint to refuse
a private model endpoint by default, and then ages its test session to check
expiry. The second process must find the account created by the first, and each
phase asserts the database landed in the configured state directory (no
`data/` appears under the extracted tree). The temporary directory is removed
on exit.

This covers #153 criterion 4 (token expiration and SSRF defaults) and
application restart on the dry-run runner. It does not cover criterion 3
(interrupted install recovery and reboot persistence): application restart on
the same runner is a different thing. Clean VM installation, host reboot, model
and desktop operation, interruption recovery, version upgrade and rollback
still require separate tests.

`Release dry run` is not a required status check, its `pull_request` path
filter covers only the release files, and it is skipped on tag pushes
(`if: github.event_name != 'push'`), so a green dry run is evidence about the
release-path change it ran on, never about the commit a tag points at; booting
the archive of a published tag remains with #153's open criterion "installs
from published artifacts". The workflow also runs the same dry run weekly
(`schedule`), so an archive that stops booting on the default branch is caught
without waiting for a release-path pull request.

On a tag push, the separate read-only `archive-boot` job checks out the
commit accepted by the gate and runs the same startup probes on its archive.
It returns the archive digest and uploads a four-line boot report only after both phases pass. Before pushing the desktop image or signing checksums, the publisher compares the rebuilt archive with that digest, downloads the exact same-run report artifact, and checks its digest, commit, archive and both success markers. The checksummed `release-boot.txt` is attached to new releases. An incomplete or mismatched inventory blocks publication before signing and again before draft promotion. A skipped or failed boot, missing digest or mismatch blocks publication. The privileged job never starts the packaged server. Previously published releases are not rewritten.
