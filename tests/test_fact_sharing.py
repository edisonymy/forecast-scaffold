"""The second answer: each run gets the facts the others found, never their forecasts."""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from bot import run_bot
from forecast_scaffold.core import DEFAULTS, Journal, geo_mean_odds, pool_mc

ROOT = Path(__file__).resolve().parents[1]
POST = {"id": 1, "title": "Will X happen?"}
BINARY = {"id": 1, "type": "binary", "title": "Will X happen?",
          "resolution_criteria": "Resolves YES per source S.",
          "scheduled_resolve_time": "2026-12-15T00:00:00Z"}
NUMERIC = {**BINARY, "type": "numeric", "open_lower_bound": True, "open_upper_bound": True,
           "scaling": {"range_min": 0.0, "range_max": 100.0, "zero_point": None}}
CHOICE = {**BINARY, "type": "multiple_choice", "options": ["A", "B"]}


def points(middle: float) -> dict[str, float]:
    return {"10": middle - 10, "25": middle - 5, "50": middle, "75": middle + 5, "90": middle + 10}


class Agent:
    """Stands in for the CLI: session n is the n-th research run, and a continued session
    reports running totals, as the real one does (checked on CLI 2.1.354)."""

    def __init__(self, first: list[dict[str, Any]], second: list[Any]) -> None:
        self.first, self.second = first, {f"s{i}": list(a) if isinstance(a, list) else [a]
                                          for i, a in enumerate(second)}
        self.calls: list[dict[str, Any]] = []
        self.lock, self.started = threading.Lock(), 0
        self.totals: dict[str, float] = {}

    def __call__(self, cmd: str, prompt: str, system: str | None, timeout: int,
                 provider: str = "subscription", **_: Any) -> tuple[str, float, str]:
        resumed = re.search(r"--resume (\S+)", cmd)
        with self.lock:
            if resumed:
                sid = resumed[1]
                payload = self.second[sid].pop(0)
            else:
                sid, payload = f"s{self.started}", self.first[self.started]
                self.started += 1
            self.calls.append({"sid": sid, "resumed": bool(resumed), "prompt": prompt,
                               "system": system, "timeout": timeout, "cmd": cmd})
        if isinstance(payload, Exception):
            raise payload
        total = self.totals[sid] = self.totals.get(sid, 0.0) + (0.1 if resumed else 1.0)
        run_bot._set_call_usage({"web_search": 7, "cost_usd_envelope": total})
        run_bot._CALL_USAGE.session = run_bot.Session(sid, total, 7)
        return f"```json\n{json.dumps(payload)}\n```", total, "m"


def draft(i: int, **estimate: Any) -> dict[str, Any]:
    return {**estimate, "reasoning": f"DRAFT-REASONING-{i}", "reference_class": f"class {i}",
            "sources": [f"https://example.com/{i}"], "facts": f"- FACT-{i} (source {i}, 1 Dec)"}


def final(i: int, **estimate: Any) -> dict[str, Any]:
    return {**estimate, "reasoning": f"FINAL-REASONING-{i}"}


def forecast(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, agent: Agent,
             question: dict[str, Any] = BINARY, *, sharing: bool = True, runs: int = 3,
             angles: list[str] | None = None, deadline: float | None = None,
             **more: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    class Client:
        def community_prediction(self, question: dict[str, Any]) -> None:
            return None

    monkeypatch.setattr(run_bot, "run_agent", agent)
    monkeypatch.setattr(run_bot, "_SHARING_ALERTED", [])
    config = json.loads(json.dumps(DEFAULTS))
    config["tiers"] = {"medium": {"draws": 5, "searches": 5, "runs": runs, "min_sources": 0,
                                  "run_angles": angles or ["P"] * runs,
                                  "share_evidence": sharing}}
    args = argparse.Namespace(**{
        "blind": False, "effort": "medium", "provider": "subscription", "timeout": 900,
        "dry_run": True, "comment": False, "budget": 0.0, "parallel_runs": 1,
        "agent_cmd": "claude -p --model m --output-format json --allowed-tools Read", **more})
    path = tmp_path / "j.jsonl"
    assert run_bot.forecast_question(Client(), POST, question, args, config,
                                     Journal(str(path)), {"usd": 0.0}, deadline)
    record = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
    trace = json.loads((tmp_path / record["trace_path"]).read_text(encoding="utf-8"))
    return record, trace


def three(agent_second: list[Any]) -> Agent:
    return Agent([draft(i, probability=p) for i, p in enumerate((0.36, 0.25, 0.15))],
                 agent_second)


FINALS = [final(i, probability=p) for i, p in enumerate((0.35, 0.36, 0.40))]


@pytest.mark.parametrize("parallel", [1, 3])
def test_second_answers_are_pooled_and_both_rounds_recorded(monkeypatch, tmp_path, parallel):
    record, trace = forecast(monkeypatch, tmp_path, agent := three(FINALS),
                             parallel_runs=parallel)
    before, after = geo_mean_odds([0.36, 0.25, 0.15]), geo_mean_odds([0.35, 0.36, 0.40])
    assert record["probability"] == pytest.approx(after)
    assert record["raw_draws"] == [0.35, 0.36, 0.40]
    assert record["raw_draws_phase1"] == [0.36, 0.25, 0.15]
    assert record["pool_phase1"] == pytest.approx(before)
    assert record["pool_phase2"] == pytest.approx(after)
    assert (record["spread_phase1"], record["spread_phase2"]) == (0.21, 0.05)
    assert record["aggregation"] == "geo_mean_odds(shared_evidence, angles=P,P,P)"
    # The published narrative argues for the number that was sent...
    assert "FINAL-REASONING-0" in record["reasoning"] and "DRAFT" not in record["reasoning"]
    assert "after sharing facts" in record["reasoning"]
    # ...and what the run researched stays its own.
    assert record["research"]["sources"] == ["https://example.com/0"]
    assert set(record["research"]["other_run_sources"]) == {
        "https://example.com/1", "https://example.com/2"}
    assert record["reference_class"] == "class 0"
    assert [(c["phase"], c["run_index"]) for c in trace["calls"]] == [
        (1, 1), (1, 2), (1, 3), (2, 1), (2, 2), (2, 3)]
    assert [c.get("facts") for c in trace["calls"][:3]] == [
        f"- FACT-{i} (source {i}, 1 Dec)" for i in range(3)]
    assert trace["pools"]["phase2"] == pytest.approx(after)
    assert trace["pools"]["phase1"] == pytest.approx(before)
    assert len(agent.calls) == 6


def test_a_run_sees_the_others_facts_and_nothing_else_of_theirs(monkeypatch, tmp_path):
    forecast(monkeypatch, tmp_path, agent := three(FINALS))
    first = [c for c in agent.calls if not c["resumed"]]
    assert all("## Facts for the other forecasters" in c["system"] for c in first)
    for call in (c for c in agent.calls if c["resumed"]):
        own = int(call["sid"][1])
        assert f"FACT-{own}" not in call["prompt"]
        assert all(f"FACT-{j}" in call["prompt"] for j in range(3) if j != own)
        assert "DRAFT-REASONING" not in call["prompt"] and "class " not in call["prompt"]
        assert not re.search(r"0\.36|0\.25|0\.15", call["prompt"])
        # The same system prompt and command, or the session's cache is lost.
        assert call["system"] == first[own]["system"]
        assert call["cmd"].startswith(first[own]["cmd"].split(" --mcp-config")[0])
        assert call["timeout"] <= run_bot.SHARE_TIMEOUT_S


def test_other_sources_are_distinct_and_separate_from_search_usage():
    calls = [
        {"phase": 1, "ok": True, "sources": [" b ", "a", "b"], "usage": {"web_search": 0}},
        {"phase": 2, "ok": True, "sources": ["c"], "usage": {"web_search": 0}},
        {"phase": 1, "ok": False, "sources": ["d"], "usage": {"web_search": 0}},
    ]
    assert run_bot.research_digest({"sources": ["a"]}, calls) == {
        "sources": ["a"], "other_run_sources": ["b"], "n_searches": 0}


def test_cost_and_searches_of_a_continued_session_are_booked_once(monkeypatch, tmp_path):
    record, trace = forecast(monkeypatch, tmp_path, three(FINALS))
    assert record["cost_usd"] == pytest.approx(3.3)
    assert record["research"]["n_searches"] == 21
    assert [c["cost_usd"] for c in trace["calls"]] == pytest.approx([1.0] * 3 + [0.1] * 3)
    assert [c["usage"]["web_search"] for c in trace["calls"]] == [7] * 3 + [0] * 3
    assert trace["calls"][3]["usage"]["cost_usd_envelope"] == pytest.approx(0.1)


def test_a_run_without_a_second_answer_keeps_its_own_first(monkeypatch, tmp_path):
    """Its own, not the pool: pooling the first answers writes into the first run's payload."""
    second = [RuntimeError("agent failed (1): boom"), FINALS[1], FINALS[2]]
    record, trace = forecast(monkeypatch, tmp_path, agent := three(second))
    assert record["raw_draws"] == [0.36, 0.36, 0.40]
    assert record["raw_draws_phase1"] == [0.36, 0.25, 0.15]
    assert record["reasoning"].count("[pooled") == 1
    assert [c["ok"] for c in trace["calls"]] == [True, True, True, False, True, True]
    assert len(agent.calls) == 6  # a failed call is not tried again


def test_an_invalid_second_answer_is_asked_for_once_more(monkeypatch, tmp_path):
    second = [[{"probability": 7}, FINALS[0]], [{"probability": 7}, {"probability": 7}], FINALS[2]]
    record, _ = forecast(monkeypatch, tmp_path, agent := three(second))
    assert record["raw_draws"] == [0.35, 0.25, 0.40]
    repair = [c for c in agent.calls if c["resumed"] and c["sid"] == "s0"][1]
    assert repair["prompt"].startswith("Your previous output was invalid")
    assert "FACT-" not in repair["prompt"]  # the session has read them
    assert record["cost_usd"] == pytest.approx(3.5)


@pytest.mark.parametrize("failure", ["calls", "pool"])
def test_nothing_after_the_first_answers_can_lose_them(monkeypatch, tmp_path, failure):
    alerts: list[str] = []
    monkeypatch.setattr(run_bot, "ops_alert", alerts.append)
    second: list[Any] = [RuntimeError("agent failed (1): boom")] * 3
    if failure == "pool":
        second, real = FINALS, run_bot.pool_runs

        def pool(state, payload, n_runs):
            if state.first is not None:
                raise ValueError("no")
            real(state, payload, n_runs)

        monkeypatch.setattr(run_bot, "pool_runs", pool)
    record, _ = forecast(monkeypatch, tmp_path, three(second))
    assert record["probability"] == pytest.approx(geo_mean_odds([0.36, 0.25, 0.15]))
    assert record["aggregation"] == "geo_mean_odds(angles=P,P,P)"
    assert "raw_draws_phase1" not in record and "pool_phase2" not in record
    assert len(alerts) == 1 and "first" in alerts[0]


def test_numeric_answers_replace_every_number_of_the_draft(monkeypatch, tmp_path):
    first = [draft(i, percentiles=points(m), p_above_upper=0.2, expected_value=m,
                   dispersion_90_10=20.0, dispersion_basis="DRAFT-SPREAD")
             for i, m in enumerate((40.0, 50.0, 60.0))]
    second = [final(0, percentiles=points(48.0)), final(1, percentiles=points(50.0)),
              final(2, percentiles=points(52.0))]
    record, trace = forecast(monkeypatch, tmp_path, Agent(first, second), NUMERIC)
    assert record["percentiles"]["50"] == pytest.approx(50.0)
    assert [r["50"] for r in record["run_percentiles"]] == [48.0, 50.0, 52.0]
    assert [r["50"] for r in record["run_percentiles_phase1"]] == [40.0, 50.0, 60.0]
    assert record["run_escapes"] == [[None, None]] * 3  # the draft's 20% does not linger
    assert record["run_escapes_phase1"] == [[None, 0.2]] * 3
    assert record["percentiles_run1"]["50"] == 40.0  # what one independent run would have sent
    assert "expected_value" not in record
    assert "DRAFT-SPREAD" not in json.dumps(record)
    assert (record["spread_phase1"], record["spread_phase2"]) == (20.0, 4.0)
    assert trace["pools"]["phase1"]["50"] == pytest.approx(50.0)


def test_multiple_choice(monkeypatch, tmp_path):
    first = [draft(i, probabilities={"A": p, "B": 1 - p}) for i, p in enumerate((0.2, 0.4, 0.6))]
    second = [final(i, probabilities={"A": p, "B": 1 - p}) for i, p in enumerate((0.5, 0.5, 0.6))]
    record, _ = forecast(monkeypatch, tmp_path, Agent(first, second), CHOICE)
    want = pool_mc([{"A": p, "B": 1 - p} for p in (0.5, 0.5, 0.6)])
    assert record["probabilities"] == pytest.approx([want["A"], want["B"]])
    assert record["probabilities_run1"] == {"A": 0.2, "B": 0.8}
    assert [r["A"] for r in record["run_probabilities_phase1"]] == [0.2, 0.4, 0.6]


@pytest.mark.parametrize("case", ["off", "one run", "deadline", "hurry", "no facts", "budget"])
def test_when_facts_are_not_shared(monkeypatch, tmp_path, case):
    first = [draft(i, probability=p) for i, p in enumerate((0.36, 0.25, 0.15))]
    if case == "no facts":
        first = [{k: v for k, v in d.items() if k != "facts"} for d in first]
    more: dict[str, Any] = {
        "off": {"sharing": False}, "one run": {"runs": 1}, "hurry": {"hurry": True},
        "deadline": {"deadline": time.monotonic() + run_bot.SHARE_MIN_LEFT_S - 5},
        "budget": {"budget": 3.0, "parallel_runs": 3}}.get(case, {})
    record, _ = forecast(monkeypatch, tmp_path, agent := Agent(first, []), **more)
    assert not any(c["resumed"] for c in agent.calls)
    assert "pool_phase2" not in record and "shared" not in record.get("aggregation", "")
    asked = "## Facts for the other forecasters" in agent.calls[0]["system"]
    assert asked == (case not in ("off", "one run"))


def test_a_market_blind_run_is_given_no_facts(monkeypatch, tmp_path):
    """They can carry market prices. Its own facts still go to the others."""
    record, _ = forecast(monkeypatch, tmp_path, agent := three([FINALS[0], FINALS[1], None]),
                         angles=["P", "P", "F"])
    assert {c["sid"] for c in agent.calls if c["resumed"]} == {"s0", "s1"}
    assert record["raw_draws"] == [0.35, 0.36, 0.15]
    assert all("FACT-2" in c["prompt"] for c in agent.calls if c["resumed"])


def test_facts_come_as_text_or_list_and_are_capped() -> None:
    assert run_bot.facts_of({"facts": ["a", "b"]}) == "- a\n- b"
    assert run_bot.facts_of({"facts": {"a": 1}}) == run_bot.facts_of({}) == ""
    assert len(run_bot.facts_of({"facts": "x" * 99_999})) == run_bot.MAX_FACTS_CHARS
    run_bot.facts_of({"facts": "\ud83d"}).encode("utf-8")
    assert "{" in run_bot.SHARED_FACTS_PROMPT.format(lists='{"a": {}}', curve="")


def fake_cli(tmp_path: Path, envelope: dict[str, Any]) -> str:
    script = tmp_path / "cli.py"
    script.write_text(f"import sys\nsys.stdin.read()\nprint({json.dumps(envelope)!r})",
                      encoding="utf-8")
    return f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}" --model m'


def test_the_session_comes_from_the_cli_and_never_from_an_earlier_call(tmp_path) -> None:
    cmd = fake_cli(tmp_path, {
        "type": "result", "result": "x", "session_id": "abc", "total_cost_usd": 0.5,
        "modelUsage": {"m": {"webSearchRequests": 3}}})
    run_bot.run_agent(cmd, "p", None, 60)
    assert run_bot.last_call_session() == run_bot.Session("abc", 0.5, 3)
    with pytest.raises(RuntimeError):
        run_bot.run_agent(fake_cli(tmp_path, {"is_error": True, "result": "no"}), "p", None, 60)
    assert run_bot.last_call_session().id == ""


def test_a_queue_that_would_miss_a_close_goes_first() -> None:
    def closing(minutes: float) -> tuple[dict[str, Any], dict[str, Any]]:
        at = datetime.now(UTC) + timedelta(minutes=minutes)
        return {}, {"scheduled_close_time": at.isoformat()}

    assert not run_bot.short_of_time([])
    assert not run_bot.short_of_time([({}, {})])
    assert not run_bot.short_of_time([closing(11)])
    assert run_bot.short_of_time([closing(9)])
    assert not run_bot.short_of_time([closing(90)] * 16)
    assert run_bot.short_of_time([closing(90)] * 18)


def test_every_pooling_tier_shares_facts() -> None:
    tiers = DEFAULTS["tiers"]
    assert {t: bool(tiers[t].get("share_evidence")) for t in tiers} == {
        "low": False, "medium": True, "high": True}
