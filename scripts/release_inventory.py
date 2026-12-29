"""Require a complete, flat inventory before releasing the checked files."""
import argparse
from pathlib import Path
import re
import sys


def verify(directory: Path, attested: bool) -> None:
    expected = {"SHA256SUMS"}
    if attested:
        expected.add("release.sigstore.json")
    entries = {entry.name: entry for entry in directory.iterdir()}
    if any(path.is_symlink() or not path.is_file() for path in entries.values()):
        raise ValueError("release directory contains a non-regular entry")
    rows = (directory / "SHA256SUMS").read_text(encoding="ascii").splitlines()
    if not rows:
        raise ValueError("empty release checksum manifest")
    for row in rows:
        match = re.fullmatch(r"[a-f0-9]{64}  ([A-Za-z0-9][A-Za-z0-9._-]*)", row)
        if not match:
            raise ValueError("invalid release checksum entry")
        name = match[1]
        if name in expected or name == "release.sigstore.json":
            raise ValueError("duplicate or reserved release checksum entry")
        expected.add(name)
    if expected != entries.keys():
        raise ValueError("release directory does not match its checksum inventory")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--attested", action="store_true")
    args = parser.parse_args()
    try:
        verify(args.directory, args.attested)
    except (OSError, ValueError) as exc:
        print(f"Release inventory refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
