"""Compatibility shim pointing at tests/_preview_spike.py."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))
from _preview_spike import Bundle, FixtureSession, make_responder, open_fixture  # noqa: E402, F401
