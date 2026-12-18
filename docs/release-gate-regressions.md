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

## Archive startup in the dry run (#153)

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

The weekly read-only `Release dry run` and release-path pull requests still
boot their own archives. For a real tag (#501), the separate read-only
`archive-boot` job checks out the gated commit, builds one source archive
and boots it with the same smoke check. A failure blocks the publisher.
The publisher downloads those exact bytes by the same-run artifact ID,
validates the archive SHA-256 and commit recorded in `release-boot.txt`,
and adds the desktop assets without rebuilding the source bundle.
The checksum manifest covers the boot report; the release verifies the
signed manifest and its files again after draft download, before promotion.
The privileged publisher never executes the archive. A read-only runner smoke
is not a live staging or install rehearsal, which remains tracked separately.
