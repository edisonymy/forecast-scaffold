"""Resolutions overlay sync (bench/sync_resolutions.py): pure helpers, no network."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))

import sync_resolutions as sr  # noqa: E402


class TestNormalizeOutcome:
    def test_binary(self) -> None:
        assert sr.normalize_outcome("binary", "yes") == (True, False)
        assert sr.normalize_outcome("binary", "no") == (False, False)
        assert sr.normalize_outcome("binary", "annulled") == (None, True)
        assert sr.normalize_outcome("binary", "ambiguous") == (None, True)

    def test_continuous_keeps_out_of_range_strings(self) -> None:
        assert sr.normalize_outcome("numeric", "993728.0") == (993728.0, False)
        assert sr.normalize_outcome("discrete", "above_upper_bound") == ("above_upper_bound", False)

    def test_multiple_choice_label_and_missing(self) -> None:
        assert sr.normalize_outcome("multiple_choice", "Alaska") == ("Alaska", False)
        assert sr.normalize_outcome("multiple_choice", None) == (None, False)


class TestPit:
    def test_linear_scaling(self) -> None:
        fv = [i / 200 for i in range(201)]
        assert sr.pit_of(fv, 50.0, {"range_min": 0, "range_max": 100}) == 0.5
        assert sr.pit_of(fv, -5.0, {"range_min": 0, "range_max": 100}) == 0.0
        assert sr.pit_of(fv, 500.0, {"range_min": 0, "range_max": 100}) == 1.0

    def test_non_numeric_or_missing_scaling(self) -> None:
        assert sr.pit_of([0.0, 1.0], "above_upper_bound", {"range_min": 0, "range_max": 1}) is None
        assert sr.pit_of([0.0, 1.0], 0.5, None) is None
        assert sr.pit_of(None, 0.5, {"range_min": 0, "range_max": 1}) is None


class TestPostId:
    def test_from_url_or_field(self) -> None:
        url = "https://www.metaculus.com/questions/45289/"
        assert sr.post_id_of({"source": {"url": url}}) == 45289
        assert sr.post_id_of({"source": {"post_id": 7, "url": "x"}}) == 7
        assert sr.post_id_of({"source": {"url": "https://example.com/"}}) is None


class TestLoaders:
    def test_journal_latest_per_question_and_dry_runs_excluded(self, tmp_path: Path) -> None:
        j = tmp_path / "j.jsonl"
        rows = [
            {"id": "a", "forecast_at": "2026-08-01T00:00:00+00:00",
             "source": {"platform": "metaculus", "question_id": 1}},
            {"id": "b", "forecast_at": "2026-08-02T00:00:00+00:00",
             "source": {"platform": "metaculus", "question_id": 1}},
            {"id": "c", "forecast_at": "2026-08-03T00:00:00+00:00", "dry_run": True,
             "source": {"platform": "metaculus", "question_id": 1}},
            {"id": "d", "forecast_at": "2026-08-03T00:00:00+00:00",
             "source": {"platform": "manifold", "question_id": "zz"}},
        ]
        j.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
        latest = sr.load_journal(j)
        assert list(latest) == [1] and latest[1]["id"] == "b"

    def test_overlay_latest_line_wins_and_missing_file(self, tmp_path: Path) -> None:
        o = tmp_path / "r.jsonl"
        assert sr.load_overlay(o) == {}
        lines = [json.dumps({"question_id": 5, "status": "closed"}),
                 json.dumps({"question_id": 5, "status": "resolved"})]
        o.write_text("\n".join(lines) + "\n", encoding="utf-8")
        assert sr.load_overlay(o)[5]["status"] == "resolved"


def _question(qid, raw="1", **scores):
    return {
        "id": qid, "status": "resolved", "type": "numeric", "resolution": raw,
        "scaling": {"range_min": 0, "range_max": 2},
        "my_forecasts": {"latest": {"forecast_values": [0, 0.4, 1]}, "score_data": scores},
    }


@pytest.fixture
def sync_files(tmp_path, monkeypatch):
    journal, overlay = tmp_path / "forecasts", tmp_path / "overlay"
    posts, calls = {}, []

    def fetch(self, post_id):
        calls.append(post_id)
        if post_id not in posts:
            raise OSError("post unavailable")
        return {"id": post_id, "group_of_questions": {"questions": posts[post_id]}}

    def run(*, limit=0, all_posts=False):
        calls.clear()
        return sr.sync(journal, overlay, sleep=0, limit=limit, verbose=True,
                       recheck_all=all_posts)

    def record(post_id, qid, day=1):
        with journal.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "id": f"{qid}-{day}", "forecast_at": f"2026-01-{day:02}",
                "source": {"platform": "metaculus", "question_id": qid, "post_id": post_id},
            }) + "\n")

    monkeypatch.setattr(sr.MetaculusClient, "post_detail", fetch)
    monkeypatch.setenv("GITHUB_RUN_NUMBER", "1")
    return posts, calls, record, run, overlay


def test_cli_fails_only_when_every_fetch_failed(sync_files, monkeypatch, tmp_path):
    posts, _, record, _, overlay = sync_files
    monkeypatch.setattr(sys, "argv", ["sync", "--journal", str(tmp_path / "forecasts"),
                                     "--overlay", str(overlay), "--sleep", "0"])
    record(1, 11)
    record(1, 12)
    record(2, 21)
    assert sr.main() != 0
    posts[1] = [_question(11), _question(12)]
    assert sr.main() == 0
    assert sr.main() == 0  # one unchanged post and one failure
    posts[2] = [_question(21)]
    assert sr.main() == 0
    monkeypatch.setenv("GITHUB_RUN_NUMBER", "3")
    assert sr.main() == 0  # nothing due


def test_recheck_final_posts_once_per_cycle_grouped_and_idempotent(sync_files, monkeypatch):
    posts, calls, record, run, overlay = sync_files
    for pid in range(1, sr.RECHECK_BUCKETS + 1):
        record(pid, 100 + pid)
        posts[pid] = [_question(100 + pid)]
    record(1, 99)
    posts[1].append(_question(99, "annulled"))
    assert run() == sr.RECHECK_BUCKETS + 1
    original = overlay.read_bytes()
    posts[1] = [_question(101, "above_upper_bound", spot_peer_score=0), _question(99, "2")]
    for index in range(1, sr.RECHECK_BUCKETS + 1):
        monkeypatch.setenv("GITHUB_RUN_NUMBER", str(index))
        assert run() == (2 if index == 1 else 0)
        assert calls == [index]
    latest = sr.load_overlay(overlay)
    assert latest[101]["outcome"] == "above_upper_bound" and latest[101]["pit"] is None
    assert latest[101]["spot_peer_score"] == 0
    assert latest[99]["outcome"] == 2 and not latest[99]["annulled"]
    assert overlay.read_bytes().startswith(original)
    monkeypatch.setattr(sr, "_now_iso", lambda: "later")
    assert run(all_posts=True) == 0
    assert len(calls) == sr.RECHECK_BUCKETS


@pytest.mark.parametrize("field", sr.SCORE_FIELDS)
def test_score_only_changes_omissions_and_retractions(sync_files, field):
    posts, _, record, run, overlay = sync_files
    record(1, 2)
    posts[1] = [_question(2, **{field: 1})]
    assert run() == 1
    posts[1] = [_question(2, **{field: 0})]
    assert run() == 1 and sr.load_overlay(overlay)[2][field] == 0
    posts[1] = [_question(2)]
    del posts[1][0]["my_forecasts"]
    assert run() == 0  # an incomplete response must not erase observed data
    posts[1] = [_question(2, **{field: None})]
    assert run() == 1 and sr.load_overlay(overlay)[2][field] is None


def test_score_removed_from_complete_mapping_on_unchanged_verdict(sync_files):
    posts, _, record, run, overlay = sync_files
    record(1, 2)
    posts[1] = [_question(2, spot_peer_score=10, peer_score=0)]
    assert run() == 1
    account = posts[1][0]["my_forecasts"]
    del account["score_data"]
    assert run() == 0
    account["score_data"] = {"peer_score": 0, "spot_peer_archived_score": 10}
    assert run() == 1
    row = sr.load_overlay(overlay)[2]
    assert row["spot_peer_score"] is None and row["peer_score"] == 0
    account["score_data"] = {}
    assert run() == 1 and sr.load_overlay(overlay)[2]["peer_score"] is None
    assert run() == 0


def test_latest_removed_clears_old_pit_but_missing_field_preserves_it(sync_files):
    posts, _, record, run, overlay = sync_files
    record(1, 2)
    posts[1] = [_question(2)]
    assert run() == 1
    account = posts[1][0]["my_forecasts"]
    del account["latest"]
    assert run() == 0 and sr.load_overlay(overlay)[2]["pit"] == 0.4
    account["latest"] = None
    assert run() == 1
    row = sr.load_overlay(overlay)[2]
    assert row["forecast_values_n"] == 0 and row["pit"] is None


@pytest.mark.parametrize("status,raw", [("resolved", "annulled"), ("annulled", None),
                                         ("open", None), ("closed", None)])
def test_invalidated_result_no_longer_scored(sync_files, status, raw):
    posts, _, record, run, overlay = sync_files
    record(1, 2)
    posts[1] = [_question(2, spot_peer_score=10)]
    assert run() == 1
    posts[1][0].update(status=status, resolution=raw)
    assert run() == 1
    row = sr.load_overlay(overlay)[2]
    assert row["status"] == ("annulled" if raw else status)
    assert row["annulled"] == (row["status"] == "annulled")
    assert row["spot_peer_score"] is row["outcome"] is row["pit"] is None


def test_partial_response_bad_post_and_correction_without_scores(sync_files):
    posts, calls, record, run, overlay = sync_files
    record(1, 4)
    record(1, 5)
    posts[1] = [_question(4, peer_score=10), _question(5, peer_score=20)]
    assert run() == 2
    record(2, 6)  # post unavailable
    posts[1] = [_question(4, None), _question(5, "2")]
    assert run() == 1 and calls == [2, 1]
    latest = sr.load_overlay(overlay)
    assert latest[4]["outcome"] == 1 and latest[4]["peer_score"] == 10
    assert latest[5]["outcome"] == 2 and latest[5]["peer_score"] is None
    posts[1] = [{"id": 4}]
    assert run() == 0 and sr.load_overlay(overlay) == latest


def test_new_questions_before_rechecks_and_new_record_immediate(sync_files):
    posts, calls, record, run, overlay = sync_files
    record(1, 1)
    posts[1] = [_question(1)]
    assert run() == 1
    record(2, 2)
    posts[2] = [_question(2)]
    assert run(limit=1) == 1 and calls == [2]
    record(2, 2, day=2)
    assert run(limit=1) == 1 and calls == [2]
    assert sr.load_overlay(overlay)[2]["record_id"] == "2-2"
    posts[1][0]["my_forecasts"]["latest"]["forecast_values"][1] = 0.75
    assert run() == 1 and sr.load_overlay(overlay)[1]["pit"] == 0.75
