"""Stored files: a job keeps what it wrote, not the whole growing journal."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
needs_bash = pytest.mark.skipif(not shutil.which("xargs"), reason="a Linux runner's tools")


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                   check=True, capture_output=True)


@needs_bash
@pytest.mark.parametrize("state", ["uncommitted", "staged", "committed", "no-origin"])
def test_only_this_jobs_files_are_kept(tmp_path: Path, state: str):
    repo, journal = tmp_path / "repo", tmp_path / "repo" / "bot" / "journal"
    (journal / "traces").mkdir(parents=True)
    (repo / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "own_journal_files.sh", repo / "scripts")
    for name in ("forecasts.jsonl", "old.jsonl", "traces/old.json", "traces/gone.json"):
        (journal / name).write_text("{}\n", encoding="utf-8")
    (repo / ".gitignore").write_text("backtests.jsonl\n", encoding="utf-8")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "published")
    if state != "no-origin":
        git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (journal / "forecasts.jsonl").write_text("{}\n{}\n", encoding="utf-8")
    (journal / "traces" / "a new one.json").write_text("{}", encoding="utf-8")
    (journal / "traces" / "gone.json").unlink()
    (journal / "backtests.jsonl").write_text("{}", encoding="utf-8")
    if state in ("staged", "committed"):
        git(repo, "add", "-A")
    if state == "committed":
        git(repo, "commit", "-qm", "not pushed")
    subprocess.run([shutil.which("bash"), "scripts/own_journal_files.sh", "../kept"], cwd=repo,
                   check=True)
    kept = {p.relative_to(tmp_path / "kept").as_posix()
            for p in (tmp_path / "kept").rglob("*") if p.is_file()}
    own = {"forecasts.jsonl", "traces/a new one.json", "backtests.jsonl"}
    assert kept == (own | {"old.jsonl", "traces/old.json"} if state == "no-origin" else own)


def test_no_journal_file_is_near_githubs_limit():
    """GitHub refuses a push with a file over 100 MB, and then no forecast would be published.
    This fails long before that: move the older rows to a file of their own."""
    big = {p.name: p.stat().st_size // 10**6 for p in (ROOT / "bot" / "journal").glob("*")
           if p.stat().st_size > 60 * 10**6}
    assert not big
