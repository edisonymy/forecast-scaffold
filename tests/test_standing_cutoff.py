"""The read-only board projection preserves the unfiltered spot split."""

import json

from bench import standing

CUTOFF = "2026-11-20T00:00:00Z"
BOARD = {"score_type": "spot_peer_tournament"}
PROJECT = {"id": 33135, "slug": "minibench-2026-11-02", "close_date": CUTOFF}


def question(qid, **kw):
    return {"id": qid, "status": "resolved", "type": "numeric",
            "question_weight": 1, "scheduled_close_time": "2026-11-02T08:59:35Z",
            "resolution_set_time": CUTOFF, **kw}


def test_rosstat_explanation_prints_next_to_the_unchanged_split(monkeypatch, tmp_path, capsys):
    late = question(46616, actual_resolve_time="2026-11-13T17:00:00Z",
                    resolution_set_time="2026-11-26T11:10:12Z")

    class Client(standing.MetaculusClient):
        def __init__(self):
            super().__init__(token="offline")

        def tournaments(self):
            return []

        def _request(self, method, path, params=None):
            assert method == "GET"
            if path == "/users/me/":
                return {"username": "bot"}
            if path == "/projects/tournaments/minibench-2026-11-02/":
                return PROJECT
            if path == "/leaderboards/project/33135/":
                return [BOARD]
            assert path == "/posts/"
            return {"results": [{"question": q} for q in (question(1), late)]}

    monkeypatch.setattr(standing, "MetaculusClient", Client)
    monkeypatch.setattr(standing, "bot_entries", lambda: [])
    path = tmp_path / "overlay.jsonl"
    path.write_text("".join(json.dumps({"question_id": i, "spot_peer_score": score}) + "\n"
                            for i, score in [(1, 2.5), (46616, 228.248)]), encoding="utf-8")
    assert standing.main(["--slugs", PROJECT["slug"], "--overlay", str(path)]) == 0
    out = capsys.readouterr().out
    assert "+230.7" in out  # raw by-type total
    assert "+2.50 over 1" in out and "46616 (+228.25)" in out


def test_cutoff_is_inclusive_and_uses_scheduled_close_and_finalize_override():
    board = {**BOARD, "finalize_time": "2026-11-21T00:00:00Z"}
    qs = [question(1, resolution_set_time="2026-11-21T01:00:00+01:00"),
          question(2, scheduled_close_time="2026-11-21T00:00:01Z", actual_close_time=CUTOFF),
          question(3, question_weight=0.5), question(4)]
    rows = {i: {"spot_peer_score": score} for i, score in enumerate([1, -5, 8, 0], 1)}
    result = standing.board_basis(qs, rows, board, PROJECT)
    assert "+5.00 over 3" in result
    assert "2 (-5.00)" in result and "3 x 0.5" in result


def test_incomplete_inputs_are_not_classified_as_late():
    qs = [question(1, resolution_set_time=None), question(2, question_weight=None),
          question(3, scheduled_close_time="invalid"), question(4)]
    rows = {i: {"spot_peer_score": 3} for i in range(1, 4)}
    note = standing.board_basis(qs, rows, BOARD, PROJECT)
    assert "incomplete timing or weight 1, 2, 3" in note and "after cutoff" not in note
    assert not standing.board_basis(qs, rows, {}, PROJECT)
    assert not standing.board_basis(qs, rows, BOARD, {})
    assert not standing.board_basis([question(1)], rows, BOARD, PROJECT)


def test_regular_tournament_uses_regular_peer_score_without_reweighting_by_coverage():
    rows = {1: {"spot_peer_score": 10, "peer_score": 2, "coverage": 0.3}}
    result = standing.board_basis([question(1)], rows, {"score_type": "peer_tournament"}, PROJECT)
    assert "using peer_score" in result and "+2.00 over 1" in result
