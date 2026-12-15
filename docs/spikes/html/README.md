# Offline HTML preview experiment (#186)

This write-up lives under `docs/spikes/html/` (outside the top-level
`docs/*.md` glob loaded by `agentcore/builtin_docs.py`) on purpose so an
unshipped experiment does not enter the agent's canonical `docs.lookup` corpus
as if interactive previews were already shipped.

Run the browser suite from the repository root with Playwright and Chromium
installed via `python3 tests/test_preview_spike.py` (which `tests/run_all.py`
discovers and runs in CI's browser job) or `python3 docs/spikes/html/check.py`.
Use only the trusted fixtures in `tests/test_preview_spike.py`. The experiment
runs outside the application: it has no upload endpoint, account, workspace
mount, or Android bridge, and the app continues to display static previews.
This spike is a prototype milestone only and does not satisfy or close `#186`.

Each fixture gets a fresh browser context (`service_workers="block"`,
`accept_downloads=False`). The outer shell (`https://viewer.invalid/`) frames
the artifact (`https://artifact.invalid/index.html`) with
`sandbox="allow-scripts"`, `allow=""`, and an accessible `title`. The HTML
document response sets a default-deny CSP (`sandbox allow-scripts;
default-src 'none'; ...`) and a deny-by-default `Permissions-Policy`. The route
handler answers only from the given in-memory `Bundle` and never retrieves a
URL or opens a path. Its `_TYPES` map is intentionally narrower than
`server/file_preview.py`'s `classify_file()` / `_IMAGE_MIMES` and must be
reconciled with `server/file_preview.py` before `#187` reviews the runtime.
`Access-Control-Allow-Origin: *` is attached only to `script` and `font`
subresources inside this fixture harness so opaque-origin ES module imports
work; that wildcard header is fixture-only and must never be copied onto
authenticated per-user `/raw` workspace routes.

The suite exercises inline and multi-file bundles (including dot-segment
relative references and an ES module), desktop (`1280x800` light) and phone
(`375x812` dark) viewports, mouse and keyboard activation, `aria-live` state
updates, canvas rendering, CSP blocking of external images even when a route
handler would fulfill them (`offline=False`), route-level aborts for stale
bundle assets, HTML-as-subresource, non-HTML frame navigation, top-frame
artifact navigation, non-`GET` requests (blocked both by CSP inside the frame
and directly in `make_responder`), and opaque-origin denial of
`parent.document`, `document.cookie`, and `fetch`. They do not establish
isolation for hostile content: browser request interception alone cannot
enforce network isolation for arbitrary code, so never use this harness to
render untrusted input.

## Architecture decision and open work

Two framing models exist for product integration and must be chosen explicitly
during `#187` review:

1. **Separate artifact origin** (what this prototype models with
   `https://artifact.invalid/`): requires widening `server/security.py:APP_CSP`
   (`frame-src 'self'`), adjusting `X-Frame-Options: SAMEORIGIN`, terminating
   TLS for a second host in the operator's reverse proxy, and deciding how
   `same_origin()` treats the artifact origin.
2. **Same-origin sandboxed preview path** (what `server/file_preview.py`
   already uses with `HTML_PREVIEW_CSP` / `RAW_CSP`): works without changing
   `APP_CSP`, but serves bytes on the app's own site, so `allow-scripts` relies
   strictly on `sandbox` without `allow-same-origin` plus `default-src 'none'`
   to prevent reaching authenticated routes.

Before enabling interactive previews:

- **Remaining under `#186`:** the in-app preview panel, Android integration,
  React and font fixtures, blocked-resource UI feedback, the revocable
  external-access consent flow (`#186` AC 3), and authenticated
  parent-DOM/cookie/API isolation checks against the real app (`#186` AC 4).
- **Tracked under `#187`:** adversarial fixtures, CSP/Permissions-Policy and
  sandbox review of the chosen framing model above, workspace-containment
  tests, and termination checks.
