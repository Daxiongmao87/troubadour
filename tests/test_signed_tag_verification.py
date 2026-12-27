"""Regression: apply_update rejects unsigned / invalid / untrusted release tags (#43).

Disposable SSH signing keys are generated in a temp dir for testing only.
Production key provisioning lives in troubadour-ops; no private key committed.
"""
from __future__ import annotations
import os, shutil, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import apply_update  # noqa: E402

def git(*a, cwd, env=None, check=True):
    r = subprocess.run(["git", *a], cwd=str(cwd), capture_output=True, text=True,
                       env={**os.environ, **(env or {})})
    if check and r.returncode != 0:
        raise RuntimeError(f"git {a} failed: {r.stderr or r.stdout}")
    return r

def main() -> int:
    fails = 0
    total = 0
    def check(label, cond, extra=""):
        nonlocal fails, total
        total += 1
        print(("PASS" if cond else "FAIL"), label, extra)
        if not cond: fails += 1

    tmp = Path(tempfile.mkdtemp(prefix="tb-sign-"))
    try:
        key = tmp / "release_key"; key2 = tmp / "other_key"
        for k in (key, key2):
            subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-C", "troubadour-release-test",
                            "-f", str(k)], check=True, capture_output=True)
        repo = tmp / "repo"; repo.mkdir()
        git("init", "-q", cwd=repo)
        git("config", "user.name", "t", cwd=repo); git("config", "user.email", "release@troubadour", cwd=repo)
        git("config", "gpg.format", "ssh", cwd=repo); git("config", "user.signingkey", str(key), cwd=repo)
        git("commit", "-q", "--allow-empty", "-m", "x", cwd=repo)
        # allowed signers for trusted key (identity = tagger principal)
        allowed = tmp / "allowed_signers"
        allowed.write_text("release@troubadour " + key.with_suffix(".pub").read_text().strip() + "\n")
        allowed_other = tmp / "allowed_other"
        allowed_other.write_text("release@troubadour " + key2.with_suffix(".pub").read_text().strip() + "\n")

        os.environ["TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS"] = "true"

        # 1. unsigned annotated tag -> reject
        git("tag", "-a", "v9.9.9", "-m", "unsigned", cwd=repo)
        os.environ.pop("TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE", None)
        try:
            apply_update._verify_tag_signature(repo, "v9.9.9"); check("unsigned tag rejected", False)
        except RuntimeError: check("unsigned tag rejected", True)

        # 2. signed annotated tag + trusted disposable key -> accept
        git("tag", "-d", "v9.9.9", cwd=repo, check=False)
        git("tag", "-s", "v9.9.9", "-m", "signed", cwd=repo, check=False) or git("tag", "-s", "-f", "v9.9.9", "-m", "signed", cwd=repo)
        os.environ["TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE"] = str(allowed)
        try:
            apply_update._verify_tag_signature(repo, "v9.9.9"); check("signed tag by trusted key accepted", True)
        except RuntimeError as e:
            check("signed tag by trusted key accepted", False, str(e)[:200])

        # 3. signed tag + signer NOT in allowed list -> reject (untrusted signer)
        os.environ["TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE"] = str(allowed_other)
        try:
            apply_update._verify_tag_signature(repo, "v9.9.9"); check("untrusted signer rejected", False)
        except RuntimeError: check("untrusted signer rejected", True)

        # 4. policy gate
        os.environ["TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS"] = "false"; os.environ.pop("TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE", None)
        check("require_signed_tags=false disables gate", apply_update._require_signed_tags() is False)
        os.environ["TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS"] = "true"
        check("require_signed_tags=true enables gate", apply_update._require_signed_tags() is True)
        os.environ["TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS"] = "off"
        check("require_signed_tags=off disables gate", apply_update._require_signed_tags() is False)

        # The Settings warning reads server.updater.require_signed_tags() while
        # the updater enforces scripts/apply_update._require_signed_tags(). Two
        # independent defaults could diverge and let the UI claim a safety the
        # code does not provide, so assert they answer identically (#52 review).
        from server import updater as updater_mod
        agree, detail = True, []
        if not hasattr(updater_mod, "require_signed_tags"):
            agree, detail = False, ["updater.require_signed_tags missing"]
        for val in (None, "", "true", "false", "FALSE", "0", "1", "no", "off", "ON",
                    " true ", "yes", "garbage"):
            if val is None:
                os.environ.pop("TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS", None)
            else:
                os.environ["TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS"] = val
            a = apply_update._require_signed_tags()
            b = getattr(updater_mod, "require_signed_tags", lambda: a)()
            if bool(a) is not bool(b):
                agree = False
                detail.append(f"{val!r}: child={a} server={b}")
        check("child updater and server report the same signature policy for every value",
              agree, "; ".join(detail))
        os.environ["TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS"] = "false"
        check("server reports the policy as OFF to the owner UI when disabled",
              getattr(updater_mod, "require_signed_tags", lambda: True)() is False)
        os.environ.pop("TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS", None)
        check("server defaults to signed (fail closed) with the variable unset",
              getattr(updater_mod, "require_signed_tags", lambda: False)() is True)

        # 5. FAIL-CLOSED DEFAULT (#52 review). The update path checks out the
        # release tag and then runs target-revision code -- pip install,
        # migrations, optional scripts/build_android.sh -- so verification that
        # defaults to off does not defend that step. Unset must mean REQUIRED.
        os.environ.pop("TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS", None)
        check("signature requirement defaults ON when unset (fail-closed)",
              apply_update._require_signed_tags() is True)

        # 6. Order, not just the flag: verification must precede every step that
        # executes target-revision code. Resolved through the AST, not str.index,
        # because a mention in a comment or a docstring is not a step (#52 review:
        # the first version of this check matched an artifact-backup comment that
        # sits above the verification call, so a correctly ordered updater failed
        # the security regression deterministically).
        import ast
        src = (ROOT / "scripts" / "apply_update.py").read_text()
        tree = ast.parse(src)

        def stmt_line(literal, what):
            """Line of the FIRST executable statement whose source contains
            `literal`. Comments and docstrings are not statements, so they
            cannot satisfy this; the first hit is the step under review
            (the rollback path repeats some of them later)."""
            hits = []
            for n in ast.walk(tree):
                seg = ast.get_source_segment(src, n)
                # single-line segments only: a def or if that SPANS the step
                # contains the literal too, and ast.walk is breadth-first, so
                # without this the enclosing statement's own line wins.
                if seg is not None and "\n" not in seg and literal in seg:
                    hits.append(n.lineno)
            if not hits:
                raise AssertionError(f"no statement contains {literal!r}")
            return min(hits)

        ln_verify = stmt_line("_verify_tag_signature(repo, tag)", "verification")
        ln_checkout = stmt_line('"checkout", "--no-overwrite-ignore", "--detach", target_rev', "checkout")
        ln_pip = stmt_line('"-m", "pip", "install"', "pip install")
        ln_migrate = stmt_line("_run_migrations(db_path, repo)", "migrations")
        ln_build = stmt_line("[str(build_script)]", "APK rebuild invocation")
        check("tag verification precedes checkout / pip install / migrations / APK rebuild",
              ln_verify < ln_checkout < ln_pip < ln_migrate < ln_build,
              f"verify={ln_verify} checkout={ln_checkout} pip={ln_pip} "
              f"migrate={ln_migrate} build={ln_build}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("TOTAL", total, "FAIL", fails)
    return 1 if fails else 0

if __name__ == "__main__":
    raise SystemExit(main())
