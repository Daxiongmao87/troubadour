"""Write the facts an Android build carries about its own instance.

    python3 scripts/android_stamp.py OUT_JSON

Standard library only (the build host need not have the server's
dependencies). Prints nothing on success; the JSON holds:

* ``web_build``  -- the id of the web UI bundled into it (server/webbuild.py),
  the same id the server reports at /api/android;
* ``csp``        -- the server's own page policy (server/security.APP_CSP),
  read from the source, so the bundled pages are held to the same rules;
* ``version``    -- pyproject.toml's version;
* ``webview_debug`` -- true only when TB_ANDROID_WEBVIEW_DEBUG=1 (test builds,
  so an emulator check can drive the WebView over DevTools). Never set it for
  an APK you hand out: anyone with the phone on USB could then read the
  page.
"""
from __future__ import annotations

import ast
import json
import os
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.webbuild import web_build  # noqa: E402  (stdlib-only module)


def app_csp() -> str:
    """APP_CSP's value, evaluated from server/security.py without importing
    it (that module needs the web framework)."""
    tree = ast.parse((ROOT / "server" / "security.py").read_text())
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and getattr(node.targets[0], "id", None) == "APP_CSP"):
            return ast.literal_eval(node.value)
    raise SystemExit("APP_CSP not found in server/security.py")


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    out = Path(argv[0])
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())[
        "project"]["version"]
    # No server address: the app asks for it on first launch, so one APK
    # serves any server on any route (android/README.md, "any server, on any route").
    out.write_text(json.dumps({"web_build": web_build(ROOT / "web"),
                               "csp": app_csp(),
                               "version": version,
                               "webview_debug": os.environ.get(
                                   "TB_ANDROID_WEBVIEW_DEBUG") == "1"},
                              indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
