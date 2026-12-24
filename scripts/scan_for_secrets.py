"""Refuse to publish files that contain a credential's value, plain or lightly disguised.

    python scripts/scan_for_secrets.py PATH... -- NAME...

Reads the values from the named environment variables and prints only names. Exit 0: clean.
3: a value was found. 2: something could not be read, which counts as not clean.
"""

from __future__ import annotations

import base64
import os
import sys
import urllib.parse
from pathlib import Path


def forms(value: str) -> set[bytes]:
    """The value and the encodings a page's instructions would most easily ask for."""
    raw = value.encode()
    found = {raw, raw[::-1], raw.hex().encode(), raw.hex().upper().encode(),
             urllib.parse.quote(value, safe="").encode()}
    for shift in range(3):  # base64 depends on where in the text the value starts
        whole = base64.b64encode(b"\0" * shift + raw)
        # Drop the characters that also encode what stands before and after the value.
        core = whole[[0, 2, 3][shift]:len(whole) - [0, 4, 4][(shift + len(raw)) % 3]]
        found |= {core, core.replace(b"+", b"-").replace(b"/", b"_")}
    return found


def scan(paths: list[Path], names: list[str]) -> list[str]:
    wanted = {name: forms(value) for name in names
              if len(value := os.environ.get(name, "").strip()) >= 8}
    hits = []
    for path in paths:
        if not path.exists():
            raise FileNotFoundError(path)
        for file in sorted(path.rglob("*")) if path.is_dir() else [path]:
            if file.is_file():
                data = file.read_bytes()
                hits += [f"{name} in {file}" for name, values in wanted.items()
                         if any(v in data for v in values)]
    return hits


def main(argv: list[str]) -> int:
    split = argv.index("--")
    try:
        hits = scan([Path(p) for p in argv[:split]], argv[split + 1:])
    except OSError as exc:
        print(f"::error::could not scan for credentials ({type(exc).__name__}) - not publishing")
        return 2
    for hit in hits:
        print(f"::error::a credential value appears in the files to publish: {hit}")
    return 3 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
