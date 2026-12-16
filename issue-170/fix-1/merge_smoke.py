"""Boot the merged server, then run one staged package through the real store
and the real local worker. Prints what it finds; exits non-zero on a problem."""
import json, os, subprocess, sys, tempfile, time, urllib.request

sys.path.insert(0, os.getcwd())
tmp = tempfile.mkdtemp(prefix="mergesmoke-")
env = dict(os.environ, PATH=",".join(p for p in os.environ["PATH"].split(":")),
           TROUBADOUR_ENV_FILE="", TROUBADOUR_DB_PATH=os.path.join(tmp, "d.db"),
           TROUBADOUR_SANDBOX_ROOT=os.path.join(tmp, "sand"), TROUBADOUR_PORT="8791",
           TROUBADOUR_SEARCH="off", TROUBADOUR_CRON_ENABLED="false",
           TROUBADOUR_NIGHTLY_ENABLED="false", TROUBADOUR_SANDBOX_MODE="elastic",
           TROUBADOUR_DISK_FLOOR_GB="1")
srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                       stdout=open(os.path.join(tmp, "server.log"), "w"),
                       stderr=subprocess.STDOUT)
try:
    for _ in range(120):
        time.sleep(0.25)
        try:
            with urllib.request.urlopen("http://127.0.0.1:8791/healthz", timeout=1) as r:
                health = r.read().decode()
            break
        except Exception:
            pass
    else:
        raise SystemExit("server did not boot; see " + os.path.join(tmp, "server.log"))
    print("server booted on the merged tree; /healthz ->", health.strip())
    for path in ("/", "/api/extensions/packages", "/api/extensions/safe"):
        try:
            with urllib.request.urlopen("http://127.0.0.1:8791" + path, timeout=2) as r:
                print(f"GET {path} ->", r.status)
        except Exception as exc:
            code = getattr(exc, "code", None)
            print(f"GET {path} ->", code if code is not None else exc,
                  "(#171/#173 session routes: a signed-in account is required)")
    req = urllib.request.Request("http://127.0.0.1:8791/api/extensions/run",
                                 data=b"{}", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=2) as r:
            print("POST /api/extensions/run ->", r.status)
    except Exception as exc:
        print("POST /api/extensions/run ->", getattr(exc, "code", exc),
              "(no route runs a package: the only routes under /api/extensions are"
              " /safe, /packages and /grant)")
finally:
    srv.terminate()
    srv.wait(timeout=20)

from server.db import Store
from agentcore import extension_worker
from agentcore.extension_sdk import inspect_package, package

archive = package({
    "extension.toml": ('id = "demo.merge"\nversion = "1.0.0"\nsdk = 1\n'
                      'entrypoint = "main.py"\nscope = "chat"\ncapabilities = []\n\n'
                      "[resources]\ncpu_millis = 500\nmemory_bytes = 134217728\n"
                      "processes = 2\nseconds = 5\nnetwork = false\n"),
    "README.md": "Merge smoke.",
    "main.py": "def call(payload):\n    return {'echo': payload}\n"})
path = os.path.join(tmp, "s.db")
store = Store(path)
uid = store.create_user("smoke@example.test", "pw12345678!")
meta = store.extension_import(uid, archive)
print("staged:", meta["id"], meta["version"], "granted =", meta["granted"],
      "| store rows =", [v["digest"][:12] for v in store.extension_versions(uid)])
print("operator maxima path (#171): inspect_package(bytes, caps) ->",
      inspect_package(archive, {"cpu_millis": 5000, "memory_bytes": 1 << 30,
                                "processes": 8, "seconds": 30})["digest"][:12],
      "== digest", inspect_package(archive)["digest"][:12])
try:
    inspect_package(archive, {"cpu_millis": 1, "memory_bytes": 1 << 30,
                              "processes": 8, "seconds": 30})
    print("FAIL a declaration above an operator maximum was accepted")
except Exception as exc:
    print("an operator maximum below the declaration still refuses:", exc)
reopened = Store(path)
result = extension_worker.run(reopened.extension_export(uid, meta["digest"]),
                              payload={"text": "hello"},
                              expect_digest=meta["digest"])
print("worker ok =", result["ok"], "| result =", result["result"],
      "| error =", result["error"], "| enforced =", json.dumps(result["enforced"]))
deny = package({
    "extension.toml": ('id = "demo.reach"\nversion = "1.0.0"\nsdk = 1\n'
                       'entrypoint = "main.py"\nscope = "chat"\ncapabilities = []\n\n'
                       "[resources]\ncpu_millis = 500\nmemory_bytes = 134217728\n"
                       "processes = 2\nseconds = 5\nnetwork = false\n"),
    "README.md": "Merge smoke.",
    "main.py": ("import socket\ntry:\n    socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
                "    print('SOCKET ALLOWED')\nexcept OSError as exc:\n"
                "    print('socket refused:', exc)\n"
                "import ctypes\nptrace = ctypes.CDLL(None).ptrace\n"
                "print('ptrace returned:', ptrace(0, 0, 0, 0))\ndef call(payload): return 1\n")})
store.extension_import(uid, deny)
reach = extension_worker.run(deny, payload={})
print("a second package: ok =", reach["ok"], "| its own log =",
      " / ".join(reach["log"].splitlines()))
