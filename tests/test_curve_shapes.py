"""Known shapes go through everything our code does to a curve, and must come out as they went in:
no cliff, spike or gap that the simulation did not have."""

from __future__ import annotations

import bisect
import json
from pathlib import Path
from statistics import NormalDist
from typing import Any

import pytest
import run_bot

from bench.curve_shapes import LIMIT, bent, check, main
from forecast_scaffold.core import _unscale_location, curve_from_samples, percentiles_to_cdf

N = 20_000


def normal(mean: float, sd: float, n: int = N) -> list[float]:
    return [NormalDist(mean, sd).inv_cdf((i + 0.5) / n) for i in range(n)]


SHAPES: dict[str, list[float]] = {
    "one peak": normal(50, 10),
    "narrow": normal(50, 2),
    "skewed": [20 + 2.718281828 ** v for v in normal(2.5, 0.6)],
    "fat tails": normal(50, 5, N * 4 // 5) + normal(50, 18, N // 5),
    # What the Eurojackpot run described on 2026-12-14, on a 0-100 range (q47345).
    "two peaks": normal(41, 6.5, N * 64 // 100) + normal(21, 5.6, N * 36 // 100),
    "against an open end": normal(92, 8),
    "small far scenario": normal(30, 5, N * 9 // 10) + normal(75, 5, N // 10),
    # Published to the nearest 10, with some doubt about that.
    "rounded figures": [10 * round(v / 10) + e for v in normal(50, 12, N * 4 // 25)
                        for e in (-1, -0.5, 0, 0.5, 1)] + normal(50, 12, N // 5),
}


def question(size: int = 201, zero_point: float | None = None) -> dict[str, Any]:
    return {"id": 1, "type": "numeric", "open_lower_bound": True, "open_upper_bound": True,
            "scaling": {"range_min": 0.0, "range_max": 100.0, "zero_point": zero_point},
            "inbound_outcome_count": None if size == 201 else size - 1}


def truth(runs: list[list[float]], size: int, zero_point: float | None) -> list[float]:
    ranked = [sorted(samples) for samples in runs]
    edges = [_unscale_location(i / (size - 1), 0.0, 100.0, zero_point) for i in range(size)]
    return [sum(bisect.bisect_right(r, e) / len(r) for r in ranked) / len(ranked) for e in edges]


def submitted(runs: list[list[float]], size: int = 201,
              zero_point: float | None = None) -> list[float]:
    """The curve the bot would post for three runs that simulated these outcomes."""
    asked = question(size, zero_point)
    answers = [curve_from_samples(samples, 0.0, 100.0, lower_open=True, upper_open=True,
                                  zero_point=zero_point, cdf_size=size) for samples in runs]
    state = run_bot.QuestionRun.__new__(run_bot.QuestionRun)
    state.__dict__.update(
        question=asked, used_angles=["P"] * 3, run_probs=[], run_probabilities=[],
        run_percentiles=[a["percentiles"] for a in answers], aggregation_note=None,
        run_escapes=[run_bot.declared_escapes(a, asked) for a in answers], pooled_cdf=None)
    payload = dict(answers[0])
    run_bot.pool_runs(state, payload, 3)
    cdf, *_ = run_bot.build_submitted_cdf(payload, asked, state.pooled_cdf)
    assert cdf is not None
    return cdf


@pytest.mark.parametrize("size,zero_point", [(201, None), (201, -5.0), (41, None)])
@pytest.mark.parametrize("name", SHAPES)
def test_no_shape_is_bent_on_the_way_out(name: str, size: int, zero_point: float | None) -> None:
    # Runs agree on the kind of shape and differ in where: rounded figures keep their steps.
    step = 10 if name == "rounded figures" else 3
    runs = [[v + shift for v in SHAPES[name]] for shift in (-step, 0, step)]
    cdf, meant = submitted(runs, size, zero_point), truth(runs, size, zero_point)
    # No more than 1 in 40 of the probability may sit on the wrong side of any value.
    assert max(abs(a - b) for a, b in zip(cdf, meant, strict=True)) < 0.025
    if name != "rounded figures":  # 47 percentiles cannot draw the walls of a narrow peak upright
        ratio, where = bent(cdf, meant)
        assert ratio < LIMIT, f"{ratio:.1f}x at slice {where}"


def test_the_check_sees_the_cliff_of_five_joined_points() -> None:
    samples = SHAPES["two peaks"]
    ranked = sorted(samples)
    five = {str(p): ranked[len(ranked) * p // 100] for p in (10, 25, 50, 75, 90)}
    cdf = percentiles_to_cdf(five, 0.0, 100.0, lower_open=True, upper_open=True,
                             interpolation="pchip")
    assert bent(cdf, truth([samples], 201, None))[0] > LIMIT


def row(runs: list[list[float]], cdf: list[float]) -> dict[str, Any]:
    answers = [curve_from_samples(r, 0.0, 100.0, lower_open=True, upper_open=True) for r in runs]
    return {"forecast_at": "2999-01-01", "submitted_cdf": cdf,
            "scaling": {"range_min": 0.0, "range_max": 100.0, "cdf_size": 201},
            "run_percentiles": [a["percentiles"] for a in answers],
            "run_escapes": [[a["p_below_lower"], a["p_above_upper"]] for a in answers]}


def test_a_live_curve_is_compared_with_what_its_runs_said(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    runs = [[v + s for v in SHAPES["rounded figures"]] for s in (-10, 0, 10)]
    good = row(runs, submitted(runs))
    moved = row(runs, submitted([[v + 5 for v in r] for r in runs]))  # peaks between the runs'
    few = {**good, "run_percentiles": [{"10": 1, "25": 2, "50": 3, "75": 4, "90": 5}] * 3}
    assert check(good) is None
    assert "off what the runs said" in str(check(moved))
    assert "five points" in str(check(few))
    journal = tmp_path / "forecasts.jsonl"
    journal.write_text(json.dumps(good) + "\n", encoding="utf-8")
    assert main(["--journal", str(journal)]) == 0
    journal.write_text(json.dumps(good) + "\n" + json.dumps(moved) + "\n", encoding="utf-8")
    assert main(["--journal", str(journal)]) == 1
    assert "2 number curves in the last 2 days, 1 bent" in capsys.readouterr().out


def test_the_platform_cap_on_one_bin_is_not_our_bend() -> None:
    # q43601 (2026-12-30): all three runs put ~73% of the mass in one bin, which the platform
    # caps at 20%. The curve the bot posted is the closest the platform allows, not a bend.
    runs = [[v + s for v in normal(50.2, 0.05)] for s in (-0.02, 0, 0.02)]
    assert check(row(runs, submitted(runs))) is None


def test_a_short_discrete_curve_has_a_looser_cap() -> None:
    # q47384: 13 outcomes, where the platform allows a bin far more than 20%.
    from bench.curve_shapes import within_cap
    cdf = [0.0, 0.05, 0.6, 0.9, *([0.95] * 9), 1.0]
    assert within_cap(cdf) == pytest.approx(cdf)
