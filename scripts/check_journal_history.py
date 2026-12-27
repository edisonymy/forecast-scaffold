"""Verify the publication jobs only append journal rows and add new traces.

Run after staging, before committing. A deliberate historical correction via a reviewed
change is separate from the unattended jobs. No question text or file contents are logged.
"""

import subprocess
from pathlib import Path

LEDGERS = ("bot/journal/forecasts.jsonl", "bot/journal/resolutions.jsonl",
           "bot/journal/provider_spend.jsonl")
TRACES = "bot/journal/traces/"


def verify(root: Path) -> bool:
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL)

    changed = git("diff", "--cached", "--name-only", "--no-renames", "-z", "--",
                  *LEDGERS, TRACES)
    if not changed:
        return True
    tracked = set(git("ls-tree", "-r", "--name-only", "-z", "HEAD", "--",
                      *LEDGERS, TRACES).split(b"\0"))
    for path in changed.rstrip(b"\0").split(b"\0"):
        if path not in tracked:
            continue
        name = path.decode("utf-8", "surrogateescape")
        if name.startswith(TRACES):
            return False
        previous = git("show", "HEAD:" + name)
        staged = git("show", ":" + name)
        if not staged.startswith(previous):
            return False
        if (previous and not previous.endswith(b"\n")
                and not staged[len(previous):].startswith(b"\n")):
            return False
    return True


if __name__ == "__main__":
    try:
        ok = verify(Path(__file__).resolve().parents[1])
    except subprocess.CalledProcessError:
        ok = False
    if not ok:
        raise SystemExit("::error::Cannot verify append-only history. Check the staged journal.")
