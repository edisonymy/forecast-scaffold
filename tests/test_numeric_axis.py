"""A source's display scale and the platform's outcome unit can differ."""

from copy import deepcopy

import pytest
import run_bot


def _discrete(unit, lo, hi, step, count):
    return {
        "type": "discrete", "unit": unit, "inbound_outcome_count": count,
        "scaling": {"nominal_min": lo, "nominal_max": hi,
                    "range_min": lo - step / 2, "range_max": hi + step / 2},
    }


@pytest.mark.parametrize("lo,hi", [(-39000, 160000), (-29000, 170000)])
def test_payroll_rounding_is_distinct_from_unit(lo, hi):
    question = _discrete("jobs", lo, hi, 1000, 200)
    question["resolution_criteria"] = "Change in payrolls rounded to the nearest thousand."
    original = deepcopy(question)
    brief = run_bot.build_brief({}, question, None)
    assert question["resolution_criteria"] in brief
    assert 'percentiles, expected_value, base_rate and dispersion_90_10 = "jobs"' in brief
    assert f"{lo} to {hi}, step 1000\n" in brief
    assert f"range_min={lo - 500}" in brief
    assert question == original


@pytest.mark.parametrize("unit", ["%", "fraction", "pp", "bp", "thousand bbl", "million $"])
def test_exact_unit_and_fractional_grid(unit):
    question = _discrete(unit, 1.75, 4.25, 0.01, 251)
    brief = run_bot.build_brief({}, question, None)
    assert f' = "{unit}"' in brief
    assert "1.75 to 4.25, step 0.01\n" in brief


def test_no_grid_inferred_from_partial_inconsistent_or_nonlinear_metadata():
    q = _discrete("counts", 0, 2, 1, 3)
    for change in ({"nominal_min": None}, {"nominal_max": "?"}, {"range_max": 2},
                   {"zero_point": 0}, {"zero_point": -10}):
        text = run_bot.numeric_axis({**q, "scaling": {**q["scaling"], **change}})
        assert '"counts"' in text and "grid" not in text
    assert "grid" not in run_bot.numeric_axis({**q, "inbound_outcome_count": 1})
    assert "grid" not in run_bot.numeric_axis({**q, "type": "numeric"})
    assert "0 to 2, step 1\n" in run_bot.numeric_axis(q)


def test_no_fabricated_unit_or_changes_to_dates_and_categoricals():
    assert run_bot.numeric_axis({"type": "numeric", "unit": "  "}) == ""
    assert run_bot.numeric_axis({"type": "numeric"}) == ""
    for kind in ("binary", "multiple_choice", "date"):
        assert run_bot.numeric_axis({"type": kind, "unit": "years"}) == ""
