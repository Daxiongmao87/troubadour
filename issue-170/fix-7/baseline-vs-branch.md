# Same suite results on `main` and on this branch

Both runs in the same VM (Python 3.12, `pip install -r requirements-dev.txt`,
Chromium 159, Docker CLI installed but no usable daemon for starting
containers).

| run | command | result |
|---|---|---|
| branch, every browser-free suite | `python3 tests/run_all.py --fast /tmp/evid_fullfast` | `suites=172 pass=3558 fail=83 skip=7 nonzero_rc=14` |
| `main` (fe37ed2), the same 14 suites that failed above | `python3 tests/run_all.py --fast /tmp/evid_base2 e2e.py test_attach_tool_server.py test_blank_completion.py test_event_hooks.py test_feed_signal.py test_lifecycle.py test_persona.py test_proactive.py test_release_workflow.py test_signed_tag_verification.py test_thinking.py test_uploads_server.py test_vault.py test_vision_payload_server.py` | `suites=14 pass=274 fail=83 skip=0 nonzero_rc=14` |

The failing set is identical: the same 14 suites, the same 83 failing checks. They
drive a real account sandbox (`docker exec`, `docker cp`) or sign artefacts, and
this VM cannot start a container at all (see `live-probe-cannot-run-here.txt`).
No extension suite is among them.

| run | command | result |
|---|---|---|
| branch, extension suites, no browser | `python3 tests/run_all.py --fast /tmp/evid_fast extension` | `suites=5 pass=200 fail=0` |
| `main`, extension suites, no browser | `python3 tests/run_all.py --fast /tmp/evid_base3 extension` | `suites=5 pass=175 fail=0` (worker suite 102 checks) |
| branch, extension suites, Chromium | `python3 tests/run_all.py --browser OUT extension` | `suites=3 pass=12 fail=0` |

The difference is the worker suite alone: **102 checks on `main`, 127 on this
branch** (+25), which is exactly the gap between the two extension totals
(175 -> 200).
