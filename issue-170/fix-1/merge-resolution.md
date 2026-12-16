# Merge of `origin/main` into `work-o-tron/issue-170`

```
$ git merge-base HEAD origin/main      # where the branch was cut
197ec52dcb6e551d02efd9e1a1e3eecd70f3d18a
$ git rev-parse origin/main            # what main moved to
983eb9b
```

`git merge --no-commit --no-ff origin/main` reported five content conflicts and no
add/add or delete conflicts:

```
CONFLICT (content): Merge conflict in CHANGELOG.md
CONFLICT (content): Merge conflict in README.md
CONFLICT (content): Merge conflict in SECURITY.md
CONFLICT (content): Merge conflict in agentcore/extension_sdk.py
CONFLICT (content): Merge conflict in docs/extension-sdk.md
```

main had landed #169 (extension Safe Mode), #171 (live account tools through a
container worker) and #173 (extension management) since the branch was cut, so
each conflict was one sentence from this branch standing next to a landed
feature from main. How each was resolved, keeping both sides:

| file | both intents | resolution |
|---|---|---|
| `agentcore/extension_sdk.py` | this branch split the validator into `_decode` + `unpack` so the worker can get the source text; #171 added a `resource_caps` parameter to `inspect_package` | kept the split and re-applied the `resource_caps` check inside `inspect_package`, still after the manifest is validated, so `tests/test_extension_packages.py`'s operator-maximum checks pass unchanged and `extension_worker` still calls `unpack` |
| `CHANGELOG.md` | this branch's `Extension worker (#170)` entry and main's `Isolated extension tests (#169, #170)` entry, both under `Extension development` | kept both, this branch's after `Package SDK (#170)` and before main's |
| `README.md` | main's Settings, grant and Safe Mode paragraphs; this branch's statement that a staged package can run in a bounded process | kept main's text verbatim and added one paragraph for the local worker, saying it has no route and that the account tools run through the container worker |
| `SECURITY.md` | main's container-dispatcher and release-publishing sections; this branch's worker section | kept main's text verbatim, moved this branch's section to its own heading "Running an extension package in a local worker" before "Release publishing", and said which controls govern which path |
| `docs/extension-sdk.md` | main's "Activate a tool in a conversation", "Isolated test worker", "Account recovery", "Verify with Docker"; this branch's worker, permissions and not-isolated sections | kept all of main's sections verbatim; this branch's became "Run a package in a local worker", the example entrypoint follows main's `main(value)`, and the text names the container runner where the two differ |

`docs/architecture.md`, `docs/generation-caps.md`, `docs/journeys/*.json` and the
suites merged cleanly; the two doc files needed one follow-up commit (`6bb5d34`)
because main's landing made three sentences on this branch false, not because of a
conflict.

Branch after the merge:
6bb5d34 docs(extensions): say which worker runs a package (#170)
6d7c006 Merge origin/main into work-o-tron/issue-170
f30534e docs(extensions): write down the boundary a worker actually draws (#170)
446fbb1 feat(extensions): deny the calls that reach past a worker's own boundary (#170)
514a435 feat(extensions): run a staged package in a bounded worker process (#170)
