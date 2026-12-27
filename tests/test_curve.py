"""``fsj.py curve``: a run's own simulated outcomes become the curve that is submitted."""

from __future__ import annotations

import json
import math
import random
from collections.abc import Callable
from pathlib import Path
from statistics import NormalDist
from typing import Any

import pytest
import run_bot

from forecast_scaffold import core
from forecast_scaffold.core import (
    curve_from_samples,
    main,
    percentiles_to_cdf,
    validate_cdf,
    validate_percentiles,
)

FIVE = {"10": 37.0, "25": 43.0, "50": 50.0, "75": 57.0, "90": 63.0}


def quantile_samples(inverse: Callable[[float], float], n: int = 40_000) -> list[float]:
    return [inverse((i + 0.5) / n) for i in range(n)]


def two_peaks() -> list[float]:
    return (quantile_samples(NormalDist(35, 5).inv_cdf, 24_000)
            + quantile_samples(NormalDist(65, 6).inv_cdf, 16_000))


def built(answer: dict[str, Any], low: float = 0.0, high: float = 100.0, *,
          lower_open: bool = True, upper_open: bool = True, size: int = 201,
          zero_point: float | None = None) -> list[float]:
    cdf = percentiles_to_cdf(
        answer["percentiles"], low, high, lower_open=lower_open, upper_open=upper_open,
        zero_point=zero_point, cdf_size=size, p_below_lower=answer.get("p_below_lower"),
        p_above_upper=answer.get("p_above_upper"), interpolation="pchip")
    assert validate_cdf(cdf, lower_open=lower_open, upper_open=upper_open, cdf_size=size) == []
    return cdf


def humps(cdf: list[float]) -> int:
    """Peaks a reader would see: at least 3% of the tallest above the dip before them."""
    mass = [b - a for a, b in zip(cdf, cdf[1:], strict=False)]
    visible = 0.03 * max(mass)
    count, low, high, rising = 0, mass[0], mass[0], True
    for m in mass:
        if rising:
            high = max(high, m)
            if m < high - visible:
                count, low, rising = count + 1, m, False
        else:
            low = min(low, m)
            if m > low + visible:
                high, rising = m, True
    return count


@pytest.mark.parametrize(("samples", "peaks"), [
    (quantile_samples(NormalDist(50, 10).inv_cdf), 1),
    (quantile_samples(NormalDist(50, 3).inv_cdf), 1),
    (two_peaks(), 2),
])
def test_the_submitted_curve_has_the_shape_that_was_simulated(
    samples: list[float], peaks: int
) -> None:
    answer = curve_from_samples(samples, 0.0, 100.0, lower_open=True, upper_open=True)
    assert validate_percentiles(answer["percentiles"]) == []
    cdf = built(answer)
    assert humps(cdf) == peaks
    ranked = sorted(samples)
    for edge in range(5, 100, 5):
        below = sum(v <= edge for v in ranked) / len(ranked)
        assert cdf[2 * edge] == pytest.approx(below, abs=0.012)


def test_five_percentiles_of_one_peak_come_out_as_several() -> None:
    # The reason the tool exists. If the five-point join ever stops doing this, say so.
    assert humps(built({"percentiles": FIVE})) > 1


def test_outcomes_outside_the_range_become_the_escape_fields() -> None:
    samples = [-5.0] * 100 + [150.0] * 700 + [40 + i / 10 for i in range(200)]
    answer = curve_from_samples(samples, 0.0, 100.0, lower_open=True, upper_open=True)
    assert (answer["p_below_lower"], answer["p_above_upper"]) == (0.1, 0.7)
    assert 40 <= answer["percentiles"]["0.5"] < answer["percentiles"]["99.5"] <= 60
    closed = curve_from_samples(samples, 0.0, 100.0, upper_open=True)
    assert "p_below_lower" not in closed
    assert closed["p_above_upper"] == pytest.approx(700 / 900, abs=1e-5)


def test_every_outcome_outside_still_makes_a_legal_curve() -> None:
    answer = curve_from_samples([9.4] * 50, 1.495, 4.205, lower_open=True, upper_open=True)
    assert answer["p_above_upper"] == 1.0
    assert 1 - built(answer, 1.495, 4.205)[-1] == pytest.approx(0.988, abs=1e-6)


def test_counts_fill_their_own_bins() -> None:
    weights = [5, 15, 22, 22, 17, 10, 5, 2, 1, 1]
    samples = [float(k) for k, w in enumerate(weights) for _ in range(w * 100)]
    cdf = built(curve_from_samples(samples, -0.5, 20.5, upper_open=True, cdf_size=22),
                -0.5, 20.5, lower_open=False, size=22)
    for k, weight in enumerate(weights[:7]):
        assert cdf[k + 1] - cdf[k] == pytest.approx(weight / 100, abs=0.012)


def test_log_scale_and_large_numbers() -> None:
    rng = random.Random(1)
    answer = curve_from_samples([math.exp(rng.gauss(5, 1)) for _ in range(20_000)],
                                1.0, 5000.0, upper_open=True, zero_point=0.0)
    assert answer["percentiles"]["50"] == pytest.approx(math.exp(5), rel=0.05)
    built(answer, 1.0, 5000.0, lower_open=False, zero_point=0.0)
    wide = curve_from_samples([math.exp(rng.gauss(0, 1.5)) for _ in range(20_000)],
                              0.001, 1e6, upper_open=True, zero_point=0.0)
    assert wide["percentiles"]["50"] == pytest.approx(1.0, rel=0.06)
    assert wide["percentiles"]["25"] == pytest.approx(math.exp(-0.6745 * 1.5), rel=0.06)
    day = 86_400.0
    dates = curve_from_samples([1.79e9 + rng.random() * 30 * day for _ in range(5000)],
                               1.79e9, 1.79e9 + 60 * day, upper_open=True)
    assert validate_percentiles(dates["percentiles"]) == []


@pytest.mark.parametrize("samples", [[], [math.nan], [-3.0]])
def test_unusable_samples_are_an_error(samples: list[float]) -> None:
    with pytest.raises(ValueError):
        curve_from_samples(samples, 0.0, 100.0, upper_open=True)


def pooled(runs: list[dict[str, float]], question: dict[str, Any] | None = None,
           escapes: list[list[float | None]] | None = None) -> list[float]:
    cdf = run_bot.pool_curves(
        runs, escapes or [[0.0, 0.0]] * len(runs), question or QUESTION)
    assert validate_cdf(cdf, lower_open=True, upper_open=True, cdf_size=201) == []
    return cdf


def test_only_the_average_has_to_fit_under_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    spike = {"10": 25.0, "25": 50.1, "40": 50.2, "50": 50.25, "75": 50.4, "90": 75.0}
    flat = {key: float(key) for key in spike}
    with monkeypatch.context() as m:
        m.setattr(core, "MAX_PMF_VALUE", 1.0)
        uncut = pooled([spike, flat, flat])
    assert 0.15 < uncut[101] - uncut[100] < 0.198
    assert pooled([spike, flat, flat]) == uncut
    capped = pooled([spike, spike, flat])
    assert capped[101] - capped[100] == pytest.approx(0.198)
    assert pooled([spike]) == built({"percentiles": spike, "p_below_lower": 0.0})


def test_a_run_that_gave_fewer_points_puts_no_spikes_in_the_average() -> None:
    # Trial of 2026-12-22 (46929): one of three runs retyped its curve at 23 levels, and the
    # average had a spike at 10%, 25% and 50%.
    whole = curve_from_samples(quantile_samples(NormalDist(75, 6).inv_cdf), 40.0, 100.0,
                               lower_open=True, upper_open=True)["percentiles"]
    fewer = {f"{p:g}": NormalDist(76, 6).inv_cdf(p / 100)
             for p in (1, 2.5, *range(5, 100, 5), 97.5, 99)}
    cdf = pooled([whole, whole, fewer],
                 {**QUESTION, "scaling": {"range_min": 40.0, "range_max": 100.0}})
    mass = [b - a for a, b in zip(cdf, cdf[1:], strict=False)]
    assert max(abs(a - 2 * b + c) for a, b, c in
               zip(mass, mass[1:], mass[2:], strict=False)) < 0.06 * max(mass)
    assert humps(cdf) == 1


def test_peaks_the_runs_agree_on_stay_where_they_put_them() -> None:
    # 45611, 2026-12-23: the figure is published to the nearest 0.1B, all three runs peaked
    # there, and averaging their percentiles put the peaks in between.
    def rounded(mean: float) -> dict[str, float]:
        values = [10 * round(v / 10) + 0.2 * e for v in
                  quantile_samples(NormalDist(mean, 12).inv_cdf, 4_000) for e in (-1, 0, 1)]
        answer: dict[str, float] = curve_from_samples(
            values, 0.0, 100.0, lower_open=True, upper_open=True)["percentiles"]
        return answer

    cdf = pooled([rounded(46), rounded(50), rounded(55)])
    near = [cdf[2 * v + 2] - cdf[2 * v - 2] for v in (40, 50, 60)]
    between = [cdf[2 * v + 2] - cdf[2 * v - 2] for v in (45, 55)]
    assert min(near) > 3 * max(between)


def test_a_run_silent_about_an_end_another_priced_counts_as_one_percent() -> None:
    whole = curve_from_samples(quantile_samples(NormalDist(50, 10).inv_cdf), 0.0, 100.0,
                               lower_open=True, upper_open=True)["percentiles"]
    cdf = pooled([whole, whole], escapes=[[None, 0.09], [None, None]])
    assert 1 - cdf[-1] == pytest.approx(0.05, abs=1e-6)
    assert cdf[0] == pytest.approx(0.001, abs=1e-6)
    assert pooled([whole, whole], escapes=[[None, 0.999], [0.5, None]])  # no rejected total


def test_a_nearly_empty_open_end_gets_a_reminder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "values.txt"

    def shown(mean: float, *flags: str) -> str:
        samples = quantile_samples(NormalDist(mean, 5).inv_cdf)
        path.write_text("\n".join(f"{v:.3f}" for v in samples), encoding="utf-8")
        assert main(["curve", "--samples", str(path), "--min=0", "--max=100", *flags]) == 0
        return capsys.readouterr().out

    reminder = "not the risk that the simulation is wrong"
    both = shown(50, "--open-lower", "--open-upper")
    assert both.count(reminder) == 2
    assert json.loads(both.strip().split("\n")[-1])["p_above_upper"] == 0.0  # advice, not a floor
    assert shown(50, "--open-upper").count(reminder) == 1  # a closed end is not mentioned
    assert reminder not in shown(90, "--open-upper")  # 2.3% is already past this one


QUESTION: dict[str, Any] = {
    "id": 1, "type": "numeric", "open_lower_bound": True, "open_upper_bound": True,
    "scaling": {"range_min": 0.0, "range_max": 100.0, "zero_point": None}}


def test_a_whole_curve_and_five_percentiles_average_as_curves() -> None:
    whole = curve_from_samples(quantile_samples(NormalDist(50, 10).inv_cdf), 0.0, 100.0,
                               lower_open=True, upper_open=True)["percentiles"]
    assert not run_bot.gave_whole_curve([FIVE, FIVE])
    assert run_bot.gave_whole_curve([whole, FIVE])
    cdf = pooled([whole, FIVE])
    assert cdf[100] == pytest.approx(0.5, abs=0.01)
    assert humps(cdf) == 1


def test_command_prints_the_drawing_and_an_answer_the_bot_accepts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "values.txt"
    path.write_text("\n".join(f"{v:.3f}" for v in two_peaks()), encoding="utf-8")
    command = run_bot.curve_section(QUESTION).split("fsj.py ")[1].split("\n")[0]
    argv = [str(path) if word == "values.txt" else word for word in command.split()]
    assert main(argv) == 0
    out = capsys.readouterr().out
    answer = json.loads(out.strip().splitlines()[-1])
    assert "#" * 40 in out
    assert run_bot.validate_payload(answer, QUESTION) == []
    assert humps(built(answer)) == 2


def test_command_warns_about_few_and_impossible_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "values.txt"
    path.write_text("-1 5 10 20", encoding="utf-8")
    assert main(["curve", "--samples", str(path), "--min=0", "--max=100", "--open-upper"]) == 0
    out = capsys.readouterr().out
    assert "25.0% of the values are past a closed bound" in out and "4 values" in out
    assert main(["curve", "--samples", str(tmp_path / "none"), "--min=0", "--max=1"]) == 2


def test_command_in_the_prompt_carries_the_question_own_scale() -> None:
    text = run_bot.curve_section({
        "type": "discrete", "open_lower_bound": False, "open_upper_bound": True,
        "inbound_outcome_count": 21,
        "scaling": {"range_min": -0.5, "range_max": 20.5, "zero_point": -1.0}})
    assert "--min=-0.5 --max=20.5 --open-upper --zero-point=-1.0 --size=22\n" in text
    assert run_bot.curve_section({"type": "numeric", "scaling": {}}) == ""
