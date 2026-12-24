"""scripts/raise_alert.sh against a stand-in for ``gh`` whose --jq is the real jq."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "raise_alert.sh"
TITLE = "Tournament bot needs attention"
BODY = "It's `whoami` and $(touch pwned) \"quoted\" \\n 100% & <b>\nsecond line £\n"
OURS, STRANGER = "app/github-actions", "someone"
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(not BASH or not shutil.which("jq"), reason="needs bash and jq")

# As GitHub answers: the bot is app/github-actions on an issue and github-actions on a comment.
GH = r'''
import json, os, re, subprocess, sys
args, home = sys.argv[1:], os.path.dirname(os.path.abspath(__file__))
state = json.load(open(os.path.join(home, "issues.json"), encoding="utf-8"))
opt = {a: args[i + 1] for i, a in enumerate(args[:-1]) if a.startswith("--")}
def log(**entry):
    with open(os.path.join(home, "calls.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
def jq(value):
    keep = opt["--json"].split(",")
    pick = lambda issue: {k: issue[k] for k in keep}
    value = [pick(i) for i in value] if isinstance(value, list) else pick(value)
    done = subprocess.run(["jq", "-r", opt["--jq"]], input=json.dumps(value).encode(),
                          capture_output=True)
    sys.stderr.buffer.write(done.stderr)
    sys.stdout.buffer.write(done.stdout.replace(b"\r\n", b"\n"))
    raise SystemExit(done.returncode)
which, _, times = os.environ.get("GH_FAILS", "").partition(":")
if args[1] == which:
    seen = os.path.join(home, "failed")
    open(seen, "a").write("x")
    if len(open(seen).read()) <= int(times):
        raise SystemExit("HTTP 403: API rate limit exceeded")
if args[1] == "list":
    phrase = re.search(r'in:title "(.*)" author:(\S+)$', opt["--search"], re.S)
    jq([i for i in state if i["state"] == "OPEN" and phrase[1].lower() in i["title"].lower()
        and i["author"]["login"] == phrase[2]][:int(opt.get("--limit", 30))])
if args[1] == "view":
    jq(next(i for i in state if str(i["number"]) == args[2]))
body = open(opt["--body-file"], encoding="utf-8", newline="").read()
log(did=args[1], to=opt.get("--title", args[2]), body=body)
'''


def ago(minutes: float) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def issue(number: int, age: float, author: str = OURS, title: str = TITLE, state: str = "OPEN",
          comments: tuple[tuple[str, float], ...] = ()) -> dict:
    return {"number": number, "title": title, "state": state, "createdAt": ago(age),
            "author": {"login": author},
            "comments": [{"author": {"login": who}, "createdAt": ago(m)} for who, m in comments]}


def raise_alert(tmp_path: Path, issues: list[dict], *extra: str, title: str = TITLE,
                fails: str = "") -> tuple[int, list[tuple[str, str]]]:
    """(exit code, what was sent to GitHub)."""
    (tmp_path / "gh.py").write_text(GH, encoding="utf-8")
    (tmp_path / "gh").write_text(
        f'#!/usr/bin/env bash\nexec "{Path(sys.executable).as_posix()}" '
        f'"{(tmp_path / "gh.py").as_posix()}" "$@"\n', encoding="utf-8", newline="\n")
    (tmp_path / "gh").chmod(0o755)
    (tmp_path / "issues.json").write_text(json.dumps(issues), encoding="utf-8")
    (tmp_path / "body.md").write_text(BODY, encoding="utf-8", newline="")
    done = subprocess.run(
        [BASH, SCRIPT.as_posix(), title, "body.md", *extra], cwd=tmp_path, check=False,
        capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "GH_FAILS": fails, "ALERT_RETRY_SECONDS": "0",
             "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"})
    print(done.stdout, done.stderr)
    log = tmp_path / "calls.jsonl"
    sent = [json.loads(x) for x in log.read_text("utf-8").splitlines()] if log.exists() else []
    assert all(s["body"] == BODY for s in sent) and not (tmp_path / "pwned").exists()
    return done.returncode, [(s["did"], s["to"]) for s in sent]


CREATED, COMMENTED = [("create", TITLE)], [("comment", "7")]


@pytest.mark.parametrize(("issues", "minutes", "sent"), [
    ([], "60", CREATED),
    ([issue(7, 300)], "60", COMMENTED),
    ([issue(7, 20)], "60", []),
    ([issue(7, 59)], "60", []),
    ([issue(7, 61)], "60", COMMENTED),
    ([issue(7, 0)], "0", COMMENTED),
    ([issue(7, 300, state="CLOSED")], "60", CREATED),
    ([issue(7, 300, comments=(("github-actions", 20),))], "60", []),
    ([issue(7, 300, comments=(("github-actions", 20), ("github-actions", 90)))], "60", []),
    # Strangers cannot keep it quiet, nor by a title that only contains ours.
    ([issue(3, 5, STRANGER)], "60", CREATED),
    ([issue(3, 5, STRANGER), issue(7, 300)], "60", COMMENTED),
    ([issue(7, 300, comments=((STRANGER, 5),))], "60", COMMENTED),
    ([issue(3, 5, title=TITLE + " again")], "60", CREATED),
    ([*(issue(100 + n, 5, title=f"Other {n}") for n in range(45)), issue(7, 300)], "60",
     COMMENTED),
])
def test_one_issue_then_comments(tmp_path, issues, minutes, sent):
    assert raise_alert(tmp_path, issues, minutes) == (0, sent)


@pytest.mark.parametrize("call", ["list", "view", "comment"])
def test_a_moment_of_trouble_at_github_does_not_lose_the_alert(tmp_path, call):
    assert raise_alert(tmp_path, [issue(7, 300)], "60", fails=f"{call}:2") == (0, COMMENTED)


def test_a_lost_alert_is_a_failure(tmp_path):
    code, sent = raise_alert(tmp_path, [issue(7, 300)], "60", fails="comment:3")
    assert code != 0 and not sent


def test_without_minutes_it_always_comments(tmp_path):
    assert raise_alert(tmp_path, [issue(7, 1)]) == (0, COMMENTED)
