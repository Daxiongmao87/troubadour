# Recovering a failed or partial release

Start from the tag and the failed **GitHub release** job of the Release run. The
job reads the state itself (`scripts/release_state.py`) and stops when it needs a
person. Never move, replace or delete a public tag, and never upload files to a
public release by hand: they would not be covered by its signed checksums.

To see the state yourself, with `TAG` set to the release tag:

```sh
gh api "repos/Daxiongmao87/troubadour/git/ref/tags/${TAG:?}"
gh api --paginate repos/Daxiongmao87/troubadour/releases \
  --jq ".[] | select(.tag_name == \"${TAG:?}\") | {draft, assets: [.assets[].name]}"
```

Only an account that can write to the repository sees drafts.

| What GitHub holds | What to do | What you end up with |
|---|---|---|
| No tag | Nothing was released. Sign the tag again from `troubadour-ops`, with a new approval | A tag, then a normal release |
| Tag, no release | Fix the cause, then run the failed jobs again | A published release |
| Tag and a draft, complete or not | Run the failed jobs again. The draft was never public and is replaced | A published release |
| An intact public release | Nothing. Running the job again checks it and changes nothing | The same release |
| A public release with a missing or damaged file, or a signature that does not verify | [Withdraw it](#withdraw-a-public-release) and release a patch | The patch is the latest release |
| A tag on another commit | Stop. Find out who moved it and when. Do not run the release again for that version | A new patch version, after the cause is known |
| Two releases for one tag | Delete only the drafts, after checking which one is public. Run the failed jobs again | One release |
| The lookup or the verification command itself failed | Run the failed jobs again. This says nothing about the release | One of the states above |

Run the failed jobs again with:

```sh
gh run rerun RUN_ID --failed
```

Use the run that the tag push started. Starting Release from the Actions tab is a
dry run and publishes nothing. GitHub allows
[another run for 30 days](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs),
and it uses the workflow and code of the tagged commit. After that, or when the fix is in the
code, release a new patch version instead.

A failed attempt can leave a desktop image in the registry. Its tag and digest are
in the job summary. It is not part of any release until a published
`sandbox-amd64.txt` names it.

## Withdraw a public release

Servers look for updates at GitHub's latest release, which skips pre-releases.
Marking the release as one stops the offer and brings back the previous good
version, if there is one:

```sh
gh release edit "${TAG:?}" --prerelease --title "Troubadour $TAG (withdrawn)"
```

Say why in the release notes. Keep the files, unless a file itself is harmful.
Servers already on that version are not moved back. They get the fix from a
higher patch version, released the normal way.
