"""Stored files: a job keeps what it wrote, not the whole growing journal."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.check_journal_history import verify

ROOT = Path(__file__).resolve().parents[1]
needs_bash = pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                   check=True, capture_output=True)


@needs_bash
@pytest.mark.parametrize("backtest", [False, True])
def test_only_this_jobs_files_are_kept(tmp_path: Path, backtest: bool):
    repo, journal = tmp_path / "repo", tmp_path / "repo" / "bot" / "journal"
    (journal / "traces").mkdir(parents=True)
    (repo / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "own_journal_files.sh", repo / "scripts")
    shutil.copy(ROOT / "scripts" / "journal_leak_guard.py", repo / "scripts")
    for name in ("forecasts.jsonl", "old.jsonl", "traces/old.json", "traces/gone.json"):
        (journal / name).write_text("{}\n", encoding="utf-8")
    (repo / ".gitignore").write_text("backtests.jsonl\n", encoding="utf-8")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "published")
    blocked = ('{"id":"2027-01-25-abcd1234","source":{"question_id":91},"probability":0.37,'
               '"forecast_at":"2027-01-25T10:00:00+00:00","url":"blocked"}\n')
    (journal / "forecasts.jsonl").write_text("{}\n{}\n" + blocked, encoding="utf-8")
    (journal / "traces" / "a new one.json").write_text("{}", encoding="utf-8")
    (journal / "traces" / "gone.json").unlink()
    (journal / "backtests.jsonl").write_text("{}\n" + blocked, encoding="utf-8")
    if backtest:
        git(repo, "add", "-f", "bot/journal/backtests.jsonl")
    alerts = tmp_path / "alerts"
    env = {**os.environ, "LEAK_PATTERNS": "blocked", "OPS_ALERTS_FILE": str(alerts),
           "PYTHONUTF8": "1",
           "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]}
    done = subprocess.run([shutil.which("bash"), "scripts/own_journal_files.sh", "../kept"],
                          cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    for text in (done.stdout, alerts.read_text(encoding="utf-8")):
        assert "2027-01-25-abcd1234" in text and "91" in text and "blocked" not in text
    assert "forecast 2027-01-25T10:00:00 [0.37]" in done.stdout
    git(repo, "commit", "-qm", "not pushed")
    (journal / "forecasts.jsonl").write_text(blocked, encoding="utf-8")
    dest = tmp_path / "kept" / "bot" / "journal"
    kept = {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()}
    own = {"forecasts.jsonl", "traces/a new one.json"}
    assert kept == (own | {"backtests.jsonl"} if backtest else own)
    assert all("blocked" not in (dest / name).read_text(encoding="utf-8") for name in kept)


def test_no_journal_file_is_near_githubs_limit():
    """GitHub refuses a push with a file over 100 MB, and then no forecast would be published.
    This fails long before that: move the older rows to a file of their own."""
    big = {p.name: p.stat().st_size // 10**6 for p in (ROOT / "bot" / "journal").glob("*")
           if p.stat().st_size > 60 * 10**6}
    assert not big


def test_autopublish_preserves_existing_history(tmp_path):
    root = tmp_path / "bot/journal"
    (root / "traces").mkdir(parents=True)
    git(tmp_path, "init", "-q")
    trace = root / "traces/old.json"
    ledger = root / "forecasts.jsonl"
    ledger.write_bytes(b'{"id":1}\n')
    trace.write_bytes(b"{}")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "originals")
    ledger.write_bytes(b'{"id":1}\n{"id":2}\n')
    (root / "traces/new.json").write_bytes(b"{}")
    git(tmp_path, "add", "-A")
    assert verify(tmp_path)
    ledger.write_bytes(b'{"id":2}\n')
    git(tmp_path, "add", "-A")
    assert not verify(tmp_path)
    ledger.write_bytes(b'{"id":1}\n')
    trace.unlink()
    git(tmp_path, "add", "-A")
    assert not verify(tmp_path)
