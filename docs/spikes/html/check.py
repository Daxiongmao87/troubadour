"""Entry point shim delegating to tests/test_preview_spike.py."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))
from test_preview_spike import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
