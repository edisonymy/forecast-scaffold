"""The last resolution snapshot can withdraw as well as replace a result."""

import json

import priors

from bench import canary
from bench.analysis import phase_pools, pooled_vs_single, research_vs_lenses


def test_last_snapshot_wins_even_when_not_scoreable(tmp_path):
    overlay = tmp_path / "overlay.jsonl"
    assert phase_pools.load_outcomes(overlay) == {}
    rows = [{"question_id": i, "status": "resolved", "outcome": True} for i in range(1, 9)]
    rows += [
        {"question_id": 1, "status": "annulled"},
        {"question_id": 2, "status": "resolved", "outcome": True, "annulled": True},
        {"question_id": 3, "status": "open", "outcome": True},
        {"question_id": 4, "status": "closed"},
        {"question_id": 5, "status": "resolved", "outcome": None},
        {"question_id": 6, "status": "resolved", "outcome": False},
        {"question_id": 7, "status": "resolved", "outcome": 0.0},
        {"question_id": 8, "status": "resolved", "outcome": "above_upper_bound"},
    ]
    overlay.write_text("\n".join(map(json.dumps, rows)) + "\n{}\npartial", encoding="utf-8")
    for reader in (phase_pools, pooled_vs_single, canary):
        assert reader.load_outcomes(overlay) == {6: False, 7: 0.0, 8: "above_upper_bound"}
    assert research_vs_lenses.outcomes(overlay) == {6: False}
    journal = [{"source": {"question_id": i}} for i in range(1, 9)]
    history = priors.resolved_history(rows, journal)
    assert {row["question_id"] for row in history} == {6, 7, 8}
