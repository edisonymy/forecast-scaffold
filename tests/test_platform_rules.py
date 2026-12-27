"""Whatever the bot's gate lets through, Metaculus must accept.

``refusals`` restates the platform's own rules (questions/serializers/common.py,
ForecastWriteSerializer, read 2026-12-22), with its rounding and its strict comparisons. Random
answers, malformed ones included, go through the bot's real path: gate, pooling, normalizing,
curve, request body.
"""

from __future__ import annotations

import json
import math
import random
import types
from typing import Any

import pytest
import run_bot
from metaculus import MetaculusClient

from forecast_scaffold.core import curve_from_samples

JUNK = [math.nan, math.inf, -1, 0, 1, True, None, "0.3", "x", "", 1e-300, 1 - 1e-16, [], 0.5]


def refusals(question: dict[str, Any], body: dict[str, Any]) -> list[str]:
    qtype = question["type"]
    field = {"binary": "probability_yes", "multiple_choice": "probability_yes_per_category"}.get(
        qtype, "continuous_cdf")
    out = [f"{k} must be empty" for k in
           ("probability_yes", "probability_yes_per_category", "continuous_cdf")
           if k != field and body[k] is not None]
    value = body[field]
    if qtype == "binary":
        return out + ([] if 0.001 <= value <= 0.999 else ["probability out of band"])
    if qtype == "multiple_choice":
        if set(value) != set(question["options"]):
            out.append("wrong options")
        if not all(0.001 <= v <= 0.999 for v in value.values()):
            out.append("option out of band")
        if not math.isclose(sum(value.values()), 1.0, rel_tol=1e-5, abs_tol=1e-8):
            out.append("does not sum to 1")
        return out
    cdf = [round(v, 10) for v in value]
    bins = question.get("inbound_outcome_count") or 200
    steps = [round(b - a, 9) for a, b in zip(cdf, cdf[1:], strict=False)]
    if len(cdf) != bins + 1:
        out.append("wrong length")
    if not all(s >= round(0.01 / bins, 9) for s in steps):
        out.append("step too small")
    if not all(s <= 0.2 * 200 / bins for s in steps):
        out.append("step too large")
    if not (cdf[0] >= 0.001 if question["open_lower_bound"] else cdf[0] == 0.0):
        out.append("lower end")
    if not (cdf[-1] <= 0.999 if question["open_upper_bound"] else cdf[-1] == 1.0):
        out.append("upper end")
    return out


class Recorder(MetaculusClient):
    def _request(self, method: str, path: str, *, params: Any = None, body: Any = None) -> Any:
        self.sent = json.loads(json.dumps(body, allow_nan=False))


def send(question: dict[str, Any], runs: list[dict[str, Any]]) -> dict[str, Any]:
    """The request body the bot would post for these accepted runs."""
    qtype = question["type"]
    state = types.SimpleNamespace(first=None, 
        question=question, used_angles=["A", "B", "C"][:len(runs)], aggregation_note=None,
        pooled_so_far=lambda: len(runs), pool_phase1=None, spread_phase1=None,
        pooled_cdf=None,
        run_probs=[r["probability"] for r in runs] if qtype == "binary" else [],
        run_probabilities=[{k: float(v) for k, v in r["probabilities"].items()} for r in runs]
        if qtype == "multiple_choice" else [],
        run_percentiles=[{k: float(v) for k, v in r["percentiles"].items()} for r in runs]
        if qtype in run_bot.CONTINUOUS else [],
        run_escapes=[run_bot.declared_escapes(r, question) for r in runs],
    )
    payload = dict(runs[0])
    run_bot.pool_runs(state, payload, 3)
    run_bot.normalize_for_platform(payload, question)
    cdf, *_ = run_bot.build_submitted_cdf(payload, question, state.pooled_cdf)
    client = Recorder(token="t")
    run_bot.submit_forecast(
        client, {"id": 1}, question, payload,
        types.SimpleNamespace(id="r", submitted_cdf=cdf, reasoning=""),
        types.SimpleNamespace(comment=False))
    return client.sent[0]


def test_discrete_tail_clears_the_rounded_minimum() -> None:
    n = 257
    question = {"id": 1, "type": "discrete", "inbound_outcome_count": n,
                "open_lower_bound": False, "open_upper_bound": True,
                "scaling": {"range_min": -0.5, "range_max": 256.5}}
    answer = curve_from_samples([256] + [257] * 9, -0.5, 256.5, upper_open=True, cdf_size=n + 1)
    assert not run_bot.validate_payload(answer, question)
    for count in (1, 3):
        assert refusals(question, send(question, [answer] * count)) == []


def test_rescaling_many_options_keeps_every_floor() -> None:
    probs = {str(i): p for i, p in enumerate([0.0] * 20 + [0.001] * 24 + [0.976])}
    question = {"id": 1, "type": "multiple_choice", "options": list(probs)}
    assert refusals(question, send(question, [{"probabilities": probs}])) == []


def random_question(rng: random.Random, qtype: str) -> dict[str, Any]:
    if qtype == "multiple_choice":
        return {"id": 1, "type": qtype, "options": [f"o{i}" for i in range(rng.randint(2, 12))]}
    if qtype == "binary":
        return {"id": 1, "type": qtype}
    low, high = rng.choice([(0.0, 100.0), (-25.0, 55.0), (1.495, 4.205), (1.79e9, 1.81e9),
                            (6.95e9, 1.205e10), (-0.5, 60.5)])
    return {"id": 1, "type": qtype,
            "scaling": {"range_min": low, "range_max": high,
                        "zero_point": rng.choice([None, None, low - (high - low) / 50])},
            "open_lower_bound": rng.random() < 0.6, "open_upper_bound": rng.random() < 0.6,
            "inbound_outcome_count": rng.choice([None, None, 2, 5, 12, 39, 41, 61, 232])}


def random_answer(rng: random.Random, question: dict[str, Any]) -> dict[str, Any]:
    if question["type"] == "binary":
        return {"probability": rng.choice([*JUNK, rng.random(), rng.random()])}
    if question["type"] == "multiple_choice":
        weights = [rng.random() * rng.choice([0, 1, 1e-4]) for _ in question["options"]]
        total = sum(weights) or 1.0
        probs: dict[str, Any] = {
            o: w / total for o, w in zip(question["options"], weights, strict=True)}
        if rng.random() < 0.3:
            probs[rng.choice(question["options"])] = rng.choice(JUNK)
        return {"probabilities": probs}
    low, high = question["scaling"]["range_min"], question["scaling"]["range_max"]
    middle, width = rng.random(), rng.choice([1e-15, 1e-9, 1e-4, 0.01, 0.1, 1.0])
    spots = sorted(min(max(middle + width * (rng.random() - 0.5), 0.0), 1.0) for _ in range(5))
    keys = ("10", "25", "50", "75", "90")
    answer: dict[str, Any] = {"percentiles": {
        k: low + (high - low) * s for k, s in zip(keys, spots, strict=True)}}
    if rng.random() < 0.3:  # a whole curve, as `fsj.py curve` prints it
        centre, spread = low + (high - low) * middle, (high - low) * width
        return curve_from_samples(
            [rng.gauss(centre, spread) for _ in range(50)] + [(low + high) / 2], low, high,
            lower_open=question["open_lower_bound"], upper_open=question["open_upper_bound"],
            zero_point=question["scaling"]["zero_point"],
            cdf_size=(question["inbound_outcome_count"] or 200) + 1)
    if rng.random() < 0.1:
        answer["percentiles"][rng.choice(keys)] = rng.choice(JUNK)
    for name in ("p_below_lower", "p_above_upper"):
        if rng.random() < 0.5:
            answer[name] = rng.choice([*JUNK, 0, rng.random(), rng.random(), 0.98, 0.997])
    return answer


@pytest.mark.parametrize("qtype", ["binary", "multiple_choice", "numeric"])
def test_metaculus_accepts_whatever_the_gate_lets_through(
    qtype: str, capsys: pytest.CaptureFixture[str]
) -> None:
    rng = random.Random(20261222)
    sent = turned_away = 0
    for _ in range(1000 if qtype == "numeric" else 3000):
        question = random_question(rng, qtype)
        answers = [random_answer(rng, question) for _ in range(rng.randint(1, 3))]
        runs = [a for a in answers if not run_bot.validate_payload(a, question)]
        turned_away += len(answers) - len(runs)
        if not runs:
            continue
        body = send(question, runs)
        assert refusals(question, body) == [], (question, runs)
        sent += 1
    capsys.readouterr()
    assert sent > 500 and turned_away > 500  # both sides of the gate were exercised


def test_the_rules_refuse_what_metaculus_refuses() -> None:
    empty = {"probability_yes": None, "probability_yes_per_category": None, "continuous_cdf": None}
    question = {"type": "numeric", "open_lower_bound": True, "open_upper_bound": True}
    flat = [0.995 + 0.004 * i / 200 for i in range(201)]
    assert refusals(question, {**empty, "continuous_cdf": flat}) == ["step too small"]
    assert refusals({"type": "binary"}, {**empty, "probability_yes": 0.0005})
    assert refusals({"type": "multiple_choice", "options": ["a", "b"]},
                    {**empty, "probability_yes_per_category": {"a": 1.0, "b": 0.0}})


def test_gate_asks_again_instead_of_failing_after_the_runs_are_paid_for() -> None:
    question = {"id": 1, "type": "numeric", "scaling": {"range_min": 0.0, "range_max": 100.0},
                "open_lower_bound": True, "open_upper_bound": True}
    values = [50.0]
    while len(values) < 5:
        values.append(math.nextafter(values[-1], 100.0))
    collapsed = dict(zip(("10", "25", "50", "75", "90"), values, strict=True))
    question["scaling"] = {"range_min": -1e6, "range_max": 1e6}
    assert "cannot be turned into a curve" in run_bot.validate_payload(
        {"percentiles": collapsed}, question)[0]
    options = {"id": 1, "type": "multiple_choice", "options": ["a", "b"]}
    assert run_bot.validate_payload({"probabilities": {"a": math.nan, "b": 0.5}}, options)
