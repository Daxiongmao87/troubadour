#!/usr/bin/env python3
"""J09-E21: share an attended X11 screen, refuse a click, approve one, then chat about it.

Runs tests/desktop/test_attended_x11.py on its own private X server. Without
Xvfb, xauth, OpenSSL and Tk the journey is recorded as not run, never as passed.
"""
import importlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

from journey_kit import Env, coverage_path, edge, record, run

SUITE = Path(__file__).resolve().parent / "desktop" / "test_attended_x11.py"
# In order: the local refusal, the approved click, and the live chat.
PROOF = ("PASS denied/panel click, approved XTEST click, new frame and green verification",
         "PASS typed text into the observed test window",
         "PASS J09-E21 packaged screen reaches multimodal request with metadata-only history",
         "PASS locked session refuses capture and withdraws control")


def missing():
    gaps = [tool for tool in ("xvfb-run", "Xvfb", "xauth", "openssl") if not shutil.which(tool)]
    try:
        importlib.import_module("tkinter")
    except ImportError:
        gaps.append("Tk for Python")
    if os.geteuid() == 0:
        gaps.append("an ordinary user account")
    return gaps


@edge("J09-E21", vps=("d",))
def attended_screen(ctx):
    done = subprocess.run([sys.executable, str(SUITE)], text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    print(done.stdout, flush=True)
    lines = done.stdout.splitlines()
    absent = [line for line in PROOF if line not in lines]
    return done.returncode == 0 and not absent, f"exit {done.returncode}, missing steps: {absent}"


if __name__ == "__main__":
    gaps = missing()
    if gaps:
        why = "needs " + ", ".join(gaps)
        report = coverage_path()
        report.parent.mkdir(parents=True, exist_ok=True)
        with open(report, "a") as out:
            out.write(record("J09-E21", "not-run", why) + "\n")
        print(f"SKIP J09-E21 [{why}]")
        raise SystemExit(0)
    raise SystemExit(run(lambda _: Env(), "J09-E21", only_registered=True))
