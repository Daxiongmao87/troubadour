# Offline HTML preview experiment (#186)

From the repository root with the existing Playwright test environment and Chromium installed, run
`python3 docs/spikes/html/check.py`. Use only the trusted fixtures in this directory.
The experiment runs outside the application. It has no upload endpoint, account,
workspace mount or Android bridge. The app continues to display static previews.

Each fixture gets a fresh offline browser context. The outer document and artifact
use separate reserved names. The iframe and document sandbox both grant scripts
without same-origin access. The default-deny CSP allows inline styles and scripts,
local resources and embedded images. The route handler answers only from the given
in-memory files. It never retrieves a URL or opens a path. Anonymous font and module
requests can read those fixture bytes. The browser context closes after each check.

The checks exercise a button, canvas pixels, computed styles, relative scripts and
images, an absent asset after switching bundles and a missing external image.
They do not establish isolation for hostile content. Browser request interception
alone cannot enforce network isolation for arbitrary code. Never use this harness
to render untrusted input.

Before enabling interactive previews, establish an independent network boundary,
authenticate the bundle selection, verify containment and termination, and review
the runtime under #187. The preview panel, Android integration, React and font
fixtures, blocked-resource feedback and revocable external consent remain open.
