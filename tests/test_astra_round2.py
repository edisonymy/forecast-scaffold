"""Invariants behind the pinned round-two analysis. No git history or network required."""

import math

import pytest

from bench.analysis.astra_round2 import (
    PROJECTS,
    at_spot,
    cited_sources,
    history_of,
    interval,
    score_band,
    tails,
)


def test_snapshot_projects_do_not_double_count_questions():
    ids = [i for project in PROJECTS.values() for i in project["question_ids"]]
    assert len(ids) == len(set(ids)) == 644
    for project in PROJECTS.values():
        for field in ("late_resolution_set", "late_scheduled_close", "spots_before_close"):
            assert set(map(int, project[field])).issubset(project["question_ids"])


def test_history_orders_live_platform_rows_and_applies_the_earlier_cutoff():
    source = {"platform": "metaculus", "question_id": "123"}
    first = {"source": source, "forecast_at": "2026-11-08T10:00:00+01:00"}
    second = {**first, "forecast_at": "2026-11-08T09:15:00Z"}
    last = {**first, "forecast_at": "2026-11-08T09:16:00Z"}
    history = history_of(
        [
            last,
            {**second, "dry_run": True},
            second,
            first,
            {**first, "source": {**source, "platform": "manifold"}},
        ]
    )
    assert history == {123: [first, second, last]}
    early, late = second["forecast_at"], last["forecast_at"]
    assert at_spot(history[123], early, late) == [first, second]
    assert at_spot(history[123], late, early) == [first, second]
    assert at_spot(history[123], late) == history[123]


def test_successful_raw_reads_are_counted_by_slot_independently_of_citations():
    calls = [
        {"sources": ["https://www.example.org/a", "report"], "usage": {"fetch_raw": 9}},
        {"sources": ["https://example.org/b", "report"], "usage": {"fetch_raw_failed": 3}},
        {"sources": ["https://example.org/a", "report"], "usage": {}},
    ]
    assert cited_sources(calls) == (1, False, True)
    for c in calls:
        c["sources"].append("https://example.org/c")
    assert cited_sources(calls) == (1, True, True)


@pytest.mark.parametrize(
    ("outcome", "band", "baseline"),
    [
        ("below_lower_bound", (0, 0.05), 0.05),
        (1, (0.05, 0.3), 0.45),  # Edge belongs to the lower bucket
        (2, (0.3, 0.9), 0.45),
        ("above_upper_bound", (0.9, 1), 0.05),
    ],
)
def test_score_band_matches_the_scored_bucket(outcome, band, baseline):
    row = {
        "scaling": {"range_min": 0, "range_max": 2, "lower_open": True, "upper_open": True},
        "submitted_cdf": [0.05, 0.3, 0.9],
    }
    score, actual = score_band(row, outcome)
    assert actual == band
    assert score == pytest.approx(50 * math.log((band[1] - band[0]) / baseline))


def test_straddling_buckets_count_only_the_overlapping_mass():
    assert tails((0.05, 0.25)) == pytest.approx(0.25)
    assert tails((0.8, 1)) == pytest.approx(0.5)
    assert tails((0, 1)) == pytest.approx(0.2)
    assert tails((0.25, 0.75), cut=0.25) == 0
    with pytest.raises(ValueError):
        tails((0.2, 0.2))


def test_block_bootstrap_keeps_whole_posts_and_weights_questions():
    scores = {1: -30, 2: 30, 3: 6}
    posts = {1: 1, 2: 1, 3: 2}
    result = interval(scores, posts.get, draws=200)
    assert result == (2, 0, 6, 2)
    assert interval(dict(reversed(scores.items())), posts.get, draws=200) == result
