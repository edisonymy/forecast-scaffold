"""State-machine tests for forecast_question's independent-runs loop.

run_agent is mocked with scripted responses, so these cover the loop logic the helper
unit tests can't: run failure recovery, budget and deadline gates, metering, cross-model
cycling, pooling per question type, and which run's payload feeds the record.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bot"))

import run_bot  # noqa: E402

from forecast_scaffold.core import (  # noqa: E402
    DEFAULTS,
    Journal,
    geo_mean_odds,
    percentiles_to_cdf,
    pool_mc,
)


def config_with_tiers(tiers: dict[str, Any]) -> dict[str, Any]:
    """A full config (production always merges DEFAULTS) with the tiers under test. A tier
    that names no run_angles gets one plain replicate ("P") per ``runs``: every bot run is
    an independent research run."""
    merged = json.loads(json.dumps(DEFAULTS))
    merged["tiers"] = {
        name: {**params, "run_angles": params.get("run_angles")
               or ["P"] * max(1, int(params.get("runs", 1)))}
        for name, params in tiers.items()
    }
    return merged


POST = {"id": 1, "title": "Will X happen?"}
QUESTION = {
    "id": 1,
    "type": "binary",
    "title": "Will X happen?",
    "resolution_criteria": "Resolves YES per source S.",
    "scheduled_resolve_time": "2026-12-15T00:00:00Z",
}


def fenced(payload: dict[str, Any]) -> str:
    return f"```json\n{json.dumps(payload)}\n```"


def receipt(directory: Path, record: dict[str, Any]) -> dict[str, Any]:
    trace = json.loads((directory / record["trace_path"]).read_text(encoding="utf-8"))
    assert trace["record_id"] == record["id"]
    assert "submission" not in record
    return trace["submission"]


def values_digest(values: Any) -> str:
    data = json.dumps(values, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


RESEARCH = {"probability": 0.30, "reasoning": "researched",
            "sources": ["https://example.com/a"], "reference_class": "class R",
            "base_rate": 0.2}


def run_payload(p: float, **extra: Any) -> dict[str, Any]:
    """A minimal valid binary run payload (these tiers set no source floor)."""
    return {"probability": p, "reasoning": "x", "sources": [], **extra}


class ScriptedAgent:
    """Replaces run_bot.run_agent; returns scripted outputs and records every call."""

    def __init__(self, outputs: list[str]) -> None:
        self.outputs = list(outputs)
        self.calls: list[dict[str, Any]] = []
        self.final_spent: float | None = None

    def __call__(self, cmd: str, prompt: str, system: str | None, timeout: int,
                 provider: str = "subscription",
                 strict_metering: bool = False) -> tuple[str, float, str]:
        self.calls.append({"cmd": cmd, "prompt": prompt, "system": system, "timeout": timeout})
        if not self.outputs:
            raise RuntimeError("script exhausted")
        out = self.outputs.pop(0)
        if out == "AGENT_FAILURE":
            raise RuntimeError("agent failed (1): boom")
        if out == "AUTH_FAILURE":
            raise RuntimeError("agent failed (1): API Error: 401")
        if out == "AGENT_TIMEOUT":
            raise run_bot.subprocess.TimeoutExpired(cmd, timeout)
        if out == "UNPRICED_VALID":
            return fenced(RESEARCH), run_bot.UNKNOWN_METERED_COST, "claude-sonnet-5"
        return out, 0.05, "claude-sonnet-5"


class StubClient:
    def community_prediction(self, question: dict[str, Any]) -> None:
        # No crowd by default: pipeline tests assert raw pooled numbers; blend
        # behavior gets its own client + tests (TestHarnessCrowdBlend).
        return None


class CrowdClient(StubClient):
    def __init__(self, value: float = 0.28) -> None:
        self.value = value

    def community_prediction(self, question: dict[str, Any]) -> float:
        return self.value


class SubmitCaptureClient(StubClient):
    """Live-mode stub: records what would hit the Metaculus API."""

    def __init__(self, *, comment_error: bool = False) -> None:
        self.submitted: list[tuple[str, Any]] = []
        self.comments: list[tuple[int, str]] = []
        self.comment_error = comment_error

    def submit_binary(self, question_id: int, probability: float) -> None:
        self.submitted.append(("binary", probability))

    def submit_multiple_choice(self, question_id: int, by_option: dict[str, float]) -> None:
        self.submitted.append(("mc", by_option))

    def submit_cdf(self, question_id: int, cdf: list[float]) -> None:
        self.submitted.append(("cdf", cdf))

    def comment(self, post_id: int, text: str, *, private: bool = True) -> None:
        if self.comment_error:
            raise RuntimeError("comment API down")
        self.comments.append((post_id, text))


def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outputs: list[str],
        config: dict[str, Any] | None = None, effort: str = "medium",
        question: dict[str, Any] | None = None, budget: float = 0.0,
        blind: bool = False, dry_run: bool = True,
        client: Any = None, deadline: float | None = None,
        comment: bool = False, provider: str = "subscription",
        spent_usd: float = 0.0, parallel_runs: int = 1,
        ) -> tuple[ScriptedAgent, dict[str, Any] | None, bool]:
    agent = ScriptedAgent(outputs)
    monkeypatch.setattr(run_bot, "run_agent", agent)
    args = argparse.Namespace(
        blind=blind, effort=effort, provider=provider, timeout=60,
        dry_run=dry_run, comment=comment, budget=budget,
        agent_cmd=("claude -p --model claude-sonnet-5 --output-format json "
                   "--allowed-tools Read,Glob,Grep,WebSearch,WebFetch"),
        parallel_runs=parallel_runs,
    )
    config = config or config_with_tiers(
        {"medium": {"draws": 5, "searches": 5, "runs": 3}}
    )
    journal_path = tmp_path / "j.jsonl"
    journal = Journal(str(journal_path))
    spent = {"usd": spent_usd}
    ok = run_bot.forecast_question(
        client or StubClient(), POST, question or QUESTION, args, config, journal, spent,
        deadline,
    )
    agent.final_spent = spent["usd"]
    agent.final_infra = spent.get("infra_failures", 0)
    agent.final_reserved = spent.get("reserved_usd", 0.0)
    record = None
    if journal_path.exists() and journal_path.read_text(encoding="utf-8").strip():
        record = json.loads(journal_path.read_text(encoding="utf-8").splitlines()[-1])
    return agent, record, ok


class TestHappyPath:
    def test_three_runs_pool_and_record(self, monkeypatch: pytest.MonkeyPatch,
                                        tmp_path: Path) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH),
            fenced(run_payload(0.20, reasoning="lens1")),
            fenced(run_payload(0.40, reasoning="lens2")),
        ])
        assert ok and record is not None
        assert record["raw_draws"] == [0.30, 0.20, 0.40]
        assert record["probability"] == pytest.approx(geo_mean_odds([0.3, 0.2, 0.4]))
        assert record["aggregation"] == "geo_mean_odds(angles=P,P,P)"
        # the RECORD payload is the first run's: its sources/reasoning/base_rate survive
        assert record["research"]["sources"] == ["https://example.com/a"]
        # v0.4.8: the pooling disclosure LEADS (truncation-proof); the narrative follows
        assert record["reasoning"].startswith("[pooled 3 independent research runs (angles P,P,P)")
        assert "researched" in record["reasoning"]
        assert record["base_rate"] == 0.2

    def test_pooling_note_survives_a_narrative_longer_than_the_record_cap(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # The record head-truncates reasoning to 4000 chars; before v0.4.8 a long
        # research narrative silently pushed the which-number-was-submitted disclosure
        # off the end of the journal and the posted comment.
        long_research = dict(RESEARCH, reasoning="researched " * 400)  # ~4400 chars
        _, record, ok = run(monkeypatch, tmp_path, [
            fenced(long_research),
            fenced(run_payload(0.20)),
            fenced(run_payload(0.40)),
        ])
        assert ok and record is not None
        assert len(record["reasoning"]) <= 4000
        assert "pooled 3 independent research runs" in record["reasoning"]

    def test_records_carry_dry_run_provenance(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # A --dry-run/--post record never reached the platform; the journal must say so
        # (pre-0.4.8 records have dry_run=None and are assumed live).
        _, record, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH),
            fenced(run_payload(0.20)),
            fenced(run_payload(0.40)),
        ])  # the harness default in these tests is dry_run=True
        assert ok and record["dry_run"] is True
        client = SubmitCaptureClient()
        _, live_record, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH),
            fenced(run_payload(0.20)),
            fenced(run_payload(0.40)),
        ], dry_run=False, client=client)
        assert ok and live_record["dry_run"] is False and client.submitted

    def test_wide_spread_pools_without_a_second_guess(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # v0.4.0: no arbiter — the pool is the aggregator even under wide disagreement;
        # the spread stays auditable in raw_draws instead of being overridden by one
        # extra context.
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH),
            fenced(run_payload(0.20, reasoning="low view")),
            fenced(run_payload(0.50, reasoning="high view")),
        ])
        assert ok and record is not None
        assert len(agent.calls) == 3  # the three runs, nothing after the pool
        assert record["probability"] == pytest.approx(geo_mean_odds([0.3, 0.2, 0.5]))
        assert record["aggregation"] == "geo_mean_odds(angles=P,P,P)"
        assert record["raw_draws"] == [0.30, 0.20, 0.50]


class TestBotCrowdBoundary:
    """v0.4.2: a bot token only ever sees other bots' aggregates — journal them as the
    benchmark, never let them into the brief (measured: the injected sandbox bot-crowd
    pulled a sighted run away from the real market consensus)."""

    def test_sighted_brief_gets_note_not_bot_aggregate(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH),
            fenced(run_payload(0.20)),
            fenced(run_payload(0.40)),
        ], client=CrowdClient(0.5))
        assert ok and record is not None
        for call in agent.calls:  # the crowd value must reach no agent context
            assert "Community prediction" not in call["prompt"]
        assert "Crowd signals" in agent.calls[0]["prompt"]
        assert record["crowd"]["value"] == 0.5  # benchmark still journaled
        assert record["crowd"]["shown_to_agent"] is False
        assert record["crowd"]["source"] == "metaculus bot aggregate"
        # 0.4.3: shown_to_agent is pinned False, so the record itself must carry the
        # mode or `score --by blind` mislabels every sighted tournament record.
        assert record["blind"] is False

    def test_blind_brief_has_neither_value_nor_note(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH),
            fenced(run_payload(0.20)),
            fenced(run_payload(0.40)),
        ], blind=True, client=CrowdClient(0.5))
        assert ok and record is not None
        for call in agent.calls:
            assert "Community prediction" not in call["prompt"]
            assert "Crowd signals" not in call["prompt"]
        assert record["crowd"]["shown_to_agent"] is False
        assert record["blind"] is True
        # blind mode NEVER harness-blends: it measures own skill against the crowd
        assert record["probability"] == pytest.approx(
            geo_mean_odds([RESEARCH["probability"], 0.20, 0.40]))


class TestHarnessNeverBlends:
    """v0.4.11 (operator decision): the harness never blends, in any mode. Market
    anchoring is the agent judgment call — contract equivalence across platforms
    cannot be checked mechanically — and the sighted brief makes the market scan a
    required, disclosed research step instead."""

    def test_sighted_with_crowd_submits_the_raw_pool(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _, record, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH),
            fenced(run_payload(0.20)),
            fenced(run_payload(0.40)),
        ], client=CrowdClient(0.28))
        assert ok and record is not None
        assert record["probability"] == pytest.approx(
            geo_mean_odds([RESEARCH["probability"], 0.20, 0.40]))
        assert "harness crowd-blend" not in record["reasoning"]
        assert record["crowd"]["value"] == 0.28  # benchmark still journaled

    def test_sighted_brief_demands_a_disclosed_market_scan(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, _, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH),
            fenced(run_payload(0.20)),
            fenced(run_payload(0.40)),
        ], client=CrowdClient(0.28))
        assert ok
        research_prompt = agent.calls[0]["prompt"]
        assert "REQUIRED research step" in research_prompt
        assert "judgment call" in research_prompt
        assert "contract" in research_prompt  # equivalence check, not arithmetic


class TestFailureRecovery:
    def test_close_leaves_room_to_submit_instead_of_repairing(self, monkeypatch, tmp_path):
        close = datetime.now(UTC) + timedelta(seconds=45)
        agent, record, ok = run(
            monkeypatch, tmp_path, [fenced(RESEARCH), fenced(RESEARCH), "invalid"],
            question=dict(QUESTION, scheduled_close_time=close.isoformat()),
            deadline=time.monotonic() + 3600,
        )
        assert ok and record["raw_draws"] == [0.3, 0.3]
        assert len(agent.calls) == 3 and all(0 < c["timeout"] < 45 for c in agent.calls)

    def test_a_short_window_without_an_answer_still_gets_a_repair(self, monkeypatch, tmp_path):
        close = datetime.now(UTC) + timedelta(seconds=8)
        agent, _, ok = run(
            monkeypatch, tmp_path, ["invalid", fenced(RESEARCH)],
            question=dict(QUESTION, scheduled_close_time=close.isoformat()),
            config=config_with_tiers({"medium": {"runs": 1}}),
        )
        assert ok and len(agent.calls) == 2 and all(0 < c["timeout"] < 8 for c in agent.calls)

    def test_one_run_overflows_but_its_peers_still_submit(self, monkeypatch, tmp_path):
        client = SubmitCaptureClient()
        agent, record, ok = run(
            monkeypatch, tmp_path,
            [fenced(RESEARCH), fenced({"probability": 10**310}), fenced(RESEARCH)],
            parallel_runs=3, dry_run=False, client=client,
        )
        assert ok and record["raw_draws"] == [0.3, 0.3] and len(client.submitted) == 1
        trace = json.loads((tmp_path / record["trace_path"]).read_text(encoding="utf-8"))
        failed, = [c for c in trace["calls"] if not c["ok"]]
        assert "OverflowError" in failed["errors"][0]
        assert agent.final_spent == pytest.approx(0.15)

    def test_a_failed_first_run_drops_out_and_the_rest_pool(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # run 1 fails both attempts; runs 2 and 3 pool, and run 2 is the spokesperson
        agent, record, ok = run(monkeypatch, tmp_path, [
            "AGENT_FAILURE", "AGENT_FAILURE",   # run 1, both attempts
            fenced(RESEARCH),                    # run 2
            fenced(run_payload(0.20)),           # run 3
        ])
        assert ok and record is not None
        assert record["raw_draws"] == [0.30, 0.20]
        assert record["aggregation"] == "geo_mean_odds(angles=P,P)"

    def test_all_research_attempts_fail_skips_question(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, ["AGENT_FAILURE"] * 6)
        assert not ok and record is None

    def test_a_failed_later_run_shrinks_pool(self, monkeypatch: pytest.MonkeyPatch,
                                             tmp_path: Path) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH),
            "AGENT_FAILURE", "AGENT_FAILURE",   # run 2 dies
            fenced(run_payload(0.40)),
        ])
        assert ok and record is not None
        assert record["raw_draws"] == [0.30, 0.40]

    def test_budget_stops_new_run_slots(self, monkeypatch: pytest.MonkeyPatch,
                                        tmp_path: Path) -> None:
        # Each scripted call costs $0.05; a $0.04 budget is exhausted by the first run
        # alone, so no further slots may start — but the question still records.
        agent, record, ok = run(monkeypatch, tmp_path, [fenced(RESEARCH)], budget=0.04)
        assert ok and record is not None
        assert len(agent.calls) == 1
        assert record.get("raw_draws") is None

    def test_openrouter_cap_decreases_across_every_agent_stage(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Start with $0.20 already spent. An invalid first attempt, its repair, and a
        # second run each report $0.05. Every new process must get only the then-current
        # invocation remainder.
        invalid = dict(RESEARCH, probability=7.3)
        agent, record, ok = run(
            monkeypatch,
            tmp_path,
            [
                fenced(invalid),
                fenced(RESEARCH),
                fenced(run_payload(0.40)),
            ],
            config=config_with_tiers(
                {"medium": {"draws": 5, "searches": 5, "runs": 2}}
            ),
            effort="medium",
            budget=1.0,
            provider="openrouter",
            spent_usd=0.20,
        )
        assert ok and record is not None
        assert len(agent.calls) == 3
        caps = []
        for call in agent.calls:
            tokens = shlex.split(call["cmd"])
            assert tokens.count("--max-budget-usd") == 1
            caps.append(float(tokens[tokens.index("--max-budget-usd") + 1]))
        assert caps == pytest.approx([0.80, 0.75, 0.70])

    def test_subscription_never_gets_metered_cli_cap(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, record, ok = run(
            monkeypatch,
            tmp_path,
            [fenced({"probability": 0.4, "reasoning": "x", "sources": []})],
            config=config_with_tiers(
                {"low": {"draws": 1, "searches": 1, "runs": 1}}
            ),
            effort="low",
            budget=1.0,
        )
        assert ok and record is not None
        assert "--max-budget-usd" not in shlex.split(agent.calls[0]["cmd"])

    def test_openrouter_unknown_cost_failure_cannot_exceed_a_small_budget(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, record, ok = run(
            monkeypatch,
            tmp_path,
            ["AGENT_FAILURE", fenced(RESEARCH)],
            budget=1.0,
            provider="openrouter",
        )
        assert not ok and record is None
        assert len(agent.calls) == 1
        # the cap is RESERVED (blocks further paid calls) but is not booked as cost
        assert agent.final_spent == pytest.approx(0.0)
        assert agent.final_reserved == pytest.approx(1.0)

    def test_in_flight_caps_are_not_available_to_sibling_runs(self):
        state = run_bot.QuestionRun(QUESTION, argparse.Namespace(),
                                    {"usd": 1.0, "reserved_usd": 2.0}, None,
                                    budget=11, hard_cap_openrouter=True)
        # Deterministic interleaving: slot 1 is still spending its $6 when slot 2 starts.
        state.call_caps[-1] = 6
        assert run_bot.metered_cmd(state, "claude") == "claude --max-budget-usd 2"
        run_bot.fail_closed_metered(state)
        run_bot.fail_closed_metered(state)
        assert state.reserved == 2 and state.call_caps == {-1: 6}
        assert run_bot.metered_cmd(state, "claude") is None

    def test_crashed_box_uses_only_remaining_budget_for_clean_read_only_attempt(
        self, monkeypatch, tmp_path
    ):
        state = run_bot.QuestionRun(QUESTION, argparse.Namespace(provider="openrouter"),
                                    {"usd": 0.0}, None, budget=8, hard_cap_openrouter=True)
        calls = []

        def fake(cmd, prompt, system, timeout, provider, **opts):
            calls.append((shlex.split(cmd), prompt, system, opts.get("workdir")))
            if len(calls) == 1:
                raise run_bot.SandboxCrash("agent failed (no usage after sandbox crash)")
            return fenced(RESEARCH), 0.5, "model"

        monkeypatch.setattr(run_bot, "run_agent", fake)
        shell = run_bot.code_tools
        cmd = shell.with_code_tools(run_bot.agent_command(), [], [], tmp_path / "settings.json")
        payload, _, errors = run_bot.research_run(
            state, cmd, "original", "base" + shell.PROMPT_SECTION, 30,
            trace_meta={"stage": "angle_research"}, workdir=tmp_path)
        assert payload and not errors and len(calls) == 2
        assert calls[1][1:] == ("original", "base", None)
        assert "stream-json" in calls[0][0] and "stream-json" not in calls[1][0]
        assert [float(tokens[tokens.index("--max-budget-usd") + 1])
                for tokens, *_ in calls] == [6, 2]
        assert state.reserved == 6 and state.cost == 0.5 and not state.call_caps
        assert state.trace_calls[0]["usage"]["read_only_fallback"] == 1

    def test_unexpected_error_preserves_the_unknown_charge(self, monkeypatch):
        state = run_bot.QuestionRun(QUESTION, argparse.Namespace(provider="openrouter"),
                                    {"usd": 0.0}, None, budget=9, hard_cap_openrouter=True)

        def broken(*args, **kwargs):
            raise OSError("pipe failed")

        monkeypatch.setattr(run_bot, "run_agent", broken)
        with pytest.raises(OSError):
            run_bot.research_run(state, "claude", "q", "system", 30)
        run_bot.settle_question_spend(state)
        assert not state.call_caps and state.spent == {"usd": 0.0, "reserved_usd": 6.0}

    def test_parallel_slots_reuse_unused_credit_after_actual_cost_arrives(
        self, monkeypatch, tmp_path
    ):
        agent, record, ok = run(monkeypatch, tmp_path, [fenced(RESEARCH)] * 3,
                                provider="openrouter", budget=1, parallel_runs=3)
        assert ok and record and len(agent.calls) == 3
        caps = [shlex.split(c["cmd"]) for c in agent.calls]
        assert [float(t[t.index("--max-budget-usd") + 1]) for t in caps] == pytest.approx(
            [1, 0.95, 0.90])
        assert agent.final_spent == pytest.approx(0.15) and not agent.final_reserved

    def test_openrouter_failure_reserves_one_call_cap_not_the_tick(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # 2026-09-21 audit: one failed call used to reserve the WHOLE --budget, so a single
        # OpenRouter blip ended the fallback tick. Now it costs one per-call cap and the
        # retry runs.
        agent, record, ok = run(
            monkeypatch, tmp_path, ["AGENT_FAILURE", fenced(RESEARCH)],
            config=config_with_tiers({"low": {"draws": 1, "searches": 1, "runs": 1}}),
            effort="low", budget=24.0, provider="openrouter",
        )
        assert ok and record is not None
        assert len(agent.calls) == 2
        cap = run_bot.OPENROUTER_PER_CALL_CAP_USD
        assert agent.final_spent == pytest.approx(0.05)  # only the real, known cost
        assert agent.final_reserved == pytest.approx(cap)
        for call in agent.calls:
            tokens = shlex.split(call["cmd"])
            assert float(tokens[tokens.index("--max-budget-usd") + 1]) <= cap

    def test_openrouter_unpriced_success_records_once_and_closes_budget(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, record, ok = run(
            monkeypatch,
            tmp_path,
            ["UNPRICED_VALID", fenced(run_payload(0.40))],
            budget=1.0,
            provider="openrouter",
        )
        assert ok and record is not None
        assert len(agent.calls) == 1
        # an unpriced (cost-unknown) success reserves its cap but journals no phantom cost
        assert agent.final_spent == pytest.approx(0.0)
        assert agent.final_reserved == pytest.approx(1.0)
        assert record.get("cost_usd", 0.0) == pytest.approx(0.0)  # no phantom cost

    def test_pooled_reasoning_carries_the_pooling_note(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Without the note the journal (and any posted comment) narrates the first run's
        # own number, not the pooled one that was actually submitted.
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH),
            fenced(run_payload(0.20)),
            fenced(run_payload(0.40)),
        ])
        assert ok and record is not None
        assert "pooled 3 independent research runs" in record["reasoning"]


class TestShapes:
    def test_single_run_tier_has_no_dossier_section(self, monkeypatch: pytest.MonkeyPatch,
                                                    tmp_path: Path) -> None:
        agent, record, ok = run(
            monkeypatch, tmp_path,
            [fenced({"probability": 0.30, "reasoning": "x", "sources": []})],
            config=config_with_tiers({"low": {"draws": 1, "searches": 1, "runs": 1}}),
            effort="low",
        )
        assert ok and record is not None
        assert "Dossier (multi-run mode" not in (agent.calls[0]["system"] or "")
        assert record.get("raw_draws") is None
        assert record.get("aggregation") is None

    def test_multiple_choice_follows_the_tier_like_every_other_type(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # v0.4.28: the old `n_runs = 1 if qtype != "binary"` rule is gone — a medium-tier MC
        # question runs the tier's 3 runs exactly like a binary. What each run must EMIT is
        # type-specific (the tier line names the shape).
        mc_question = {**QUESTION, "type": "multiple_choice", "options": ["A", "B"]}
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced({"probabilities": {"A": 0.6, "B": 0.4}, "reasoning": "x", "sources": []}),
            fenced({"probabilities": {"A": 0.5, "B": 0.5}, "reasoning": "x", "sources": []}),
            fenced({"probabilities": {"A": 0.7, "B": 0.3}, "reasoning": "x", "sources": []}),
        ], question=mc_question)
        assert ok and record is not None
        assert len(agent.calls) == 3
        for call in agent.calls:
            assert "produce ONE final set of option probabilities" in (call["system"] or "")
            assert "Dossier (multi-run mode" not in (call["system"] or "")

    def test_fast_proxies_recorded_for_slow_questions(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        slow_q = {**QUESTION, "scheduled_resolve_time": "2027-09-01T00:00:00Z"}
        research = {**RESEARCH, "fast_proxies": [
            {"question": "Will the interim report be published by August 15?",
             "criterion": "per agency site", "resolve_by": "2026-08-20",
             "probability": 0.7},
        ]}
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(research),
            fenced(run_payload(0.20)),
            fenced(run_payload(0.40)),
        ], question=slow_q)
        assert ok and record is not None
        assert "Fast proxies (slow question)" in (agent.calls[0]["system"] or "")
        journal_lines = [json.loads(line) for line in
                         (tmp_path / "j.jsonl").read_text(encoding="utf-8").splitlines()]
        assert len(journal_lines) == 2
        proxy = journal_lines[-1]
        # the parent record is first; the proxy links back to it
        assert proxy["fast_proxy"] is True
        assert proxy["dry_run"] is True
        assert proxy["parent_id"] == journal_lines[0]["id"]
        assert proxy["probability"] == 0.7

    @pytest.mark.parametrize("bad", [
        {"fast_proxies": {"question": "not a list"}},
        {"fast_proxies": [{"probability": 10**500}]},
        {"raw_draws": 3, "what_would_change_my_mind": None, "sources": 7},
        {"percentiles_pre_guard": {"50": "invented"}},
    ])
    def test_optional_metadata_cannot_block_a_valid_answer(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad: dict[str, Any],
    ) -> None:
        client = SubmitCaptureClient()
        config = config_with_tiers({"medium": {"draws": 1, "searches": 1, "runs": 1}})
        agent, record, ok = run(monkeypatch, tmp_path, [fenced({**RESEARCH, **bad})],
                                config=config, dry_run=False, client=client)
        assert ok and len(agent.calls) == 1
        assert client.submitted == [("binary", 0.30)]
        assert record and record["probability"] == 0.30
        assert "percentiles_pre_guard" not in record

    @pytest.mark.parametrize("break_parent", [False, True])
    def test_only_the_primary_append_is_required_before_submission(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, break_parent: bool,
    ) -> None:
        client = SubmitCaptureClient()
        original = Journal.append

        def append(journal: Journal, record: Any) -> None:
            if break_parent or record.question == "First":
                raise OSError("write failed")
            original(journal, record)

        monkeypatch.setattr(Journal, "append", append)
        payload = {**RESEARCH, "fast_proxies": [
            {"question": q, "resolve_by": "2027-01-31", "probability": 0.6}
            for q in ("First", "Second")
        ]}
        if break_parent:
            with pytest.raises(OSError, match="write failed"):
                run(monkeypatch, tmp_path, [fenced(payload)] * 3, dry_run=False, client=client)
            assert not client.submitted
            return
        _, proxy, ok = run(monkeypatch, tmp_path, [fenced(payload)] * 3,
                           dry_run=False, client=client)
        assert ok and proxy and proxy["question"] == "Second" and not proxy["dry_run"]
        assert len(client.submitted) == 1
        assert client.submitted[0][1] == pytest.approx(0.30)

    def test_run_models_take_the_last_runs_one_each(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # run_models is the candidate slot: each entry takes ONE run, counted from the last,
        # so one candidate carries one run of the pool, never most of it. The first run
        # always keeps the command's own model; each trace entry names the model used.
        config = config_with_tiers({"medium": {
            "draws": 5, "searches": 5, "runs": 4,
            "run_models": ["claude-opus-4-8", "claude-haiku-4-5"],
        }})
        agent = ScriptedAgent([fenced(RESEARCH)] + [fenced(run_payload(p))
                                                    for p in (0.20, 0.40, 0.50)])

        def model_echo(cmd: str, *a: Any, **k: Any) -> tuple[str, float, str]:
            out, cost, _ = agent(cmd, *a, **k)
            return out, cost, run_bot._model_from_cmd(cmd)

        args = argparse.Namespace(
            blind=False, effort="medium", provider="subscription", timeout=60,
            dry_run=True, comment=False, budget=0.0, parallel_runs=1,
            agent_cmd=("claude -p --model claude-sonnet-5 --output-format json "
                       "--allowed-tools Read,Glob,Grep,WebSearch,WebFetch"),
        )
        monkeypatch.setattr(run_bot, "run_agent", model_echo)
        journal = Journal(str(tmp_path / "j.jsonl"))
        assert run_bot.forecast_question(StubClient(), POST, QUESTION, args, config, journal,
                                         {"usd": 0.0}, None)
        models = [run_bot._model_from_cmd(call["cmd"]) for call in agent.calls]
        assert models == ["claude-sonnet-5", "claude-sonnet-5", "claude-opus-4-8",
                          "claude-haiku-4-5"]
        # the per-run command keeps its deny list after the model swap
        for call in agent.calls:
            assert run_bot.ALWAYS_DISALLOWED in call["cmd"]
        record = json.loads((tmp_path / "j.jsonl").read_text(encoding="utf-8").splitlines()[0])
        assert record["model"] == "claude-sonnet-5"  # the spokesperson (first) run's
        assert record["raw_draws"] == [0.30, 0.20, 0.40, 0.50]  # the canary is in the pool
        trace = json.loads((tmp_path / record["trace_path"]).read_text(encoding="utf-8"))
        assert [c["model"] for c in trace["calls"]] == models

    def test_run_models_get_openrouter_slugs_on_openrouter(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH), fenced(run_payload(0.20)),
        ], config=config_with_tiers({"medium": {
            "draws": 5, "searches": 5, "runs": 2, "run_models": ["claude-haiku-4-5"],
        }}), provider="openrouter", budget=10.0)
        assert ok and record is not None
        assert "--model anthropic/claude-sonnet-5" in agent.calls[0]["cmd"]
        assert "--model anthropic/claude-haiku-4.5" in agent.calls[1]["cmd"]

    def test_no_run_models_means_every_run_uses_the_command_model(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, _, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH), fenced(run_payload(0.20)), fenced(run_payload(0.40)),
        ])
        assert ok
        assert all(run_bot._model_from_cmd(c["cmd"]) == "claude-sonnet-5"
                   for c in agent.calls)

    def test_collapsed_ensemble_is_marked_single_run(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Both later slots die -> the lone first-run number is submitted. Right call,
        # but the journal must say the intended ensemble never happened, or scoring
        # credits "the ensemble" with a forecast no ensemble made.
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(RESEARCH),
            "AGENT_FAILURE", "AGENT_FAILURE",
            "AGENT_FAILURE", "AGENT_FAILURE",
        ])
        assert ok and record is not None
        assert record["probability"] == 0.30
        assert record["aggregation"] == "single_run(of 3 intended)"


class TestNonBinaryPooling:
    """v0.4.28: continuous and MC questions pool independent runs the way binaries always
    have, and journal the single-run counterfactual (`percentiles_run1` /
    `probabilities_run1` — the first run's own answer, which is exactly what the old
    forced-single-run harness would have submitted) so the change is scored PAIRED at
    resolution by bench/analysis/pooled_vs_single.py."""

    NUMERIC_Q = {
        **QUESTION, "type": "numeric",
        "scaling": {"range_min": 0.0, "range_max": 200.0, "zero_point": None},
        "open_lower_bound": False, "open_upper_bound": True,
    }
    LOG_Q = {
        **QUESTION, "type": "numeric",
        "scaling": {"range_min": 10.0, "range_max": 10000.0, "zero_point": 0.0},
        "open_lower_bound": False, "open_upper_bound": False,
    }
    MC_Q = {**QUESTION, "type": "multiple_choice", "options": ["A", "B", "C"]}
    KEYS = ("10", "25", "50", "75", "90")

    @classmethod
    def pcts(cls, *values: float) -> dict[str, float]:
        return dict(zip(cls.KEYS, [float(v) for v in values], strict=True))

    @classmethod
    def numeric(cls, *values: float, **extra: Any) -> dict[str, Any]:
        return {"percentiles": cls.pcts(*values), "reasoning": "x", "sources": [], **extra}

    # Payrolls resolve in jobs, one step per thousand; the live runs of 2026-10-12 and
    # 2026-11-14 had sessions answer 60 and 83 where the others said 62,000 and 88,000.
    JOBS_Q = {**QUESTION, "type": "discrete", "inbound_outcome_count": 200,
              "open_lower_bound": True, "open_upper_bound": True,
              "scaling": {"range_min": -29500.0, "range_max": 170500.0, "zero_point": None}}

    def test_an_answer_in_thousands_is_sent_back_once(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: Any
    ) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(self.numeric(11, 45, 83, 118, 147)),
            fenced(self.numeric(11000, 45000, 83000, 118000, 147000)),
            fenced(self.numeric(12000, 50000, 88000, 120000, 152000)),
            fenced(self.numeric(8000, 45000, 82000, 115000, 145000)),
        ], question=self.JOBS_Q)
        assert ok and record is not None
        assert len(agent.calls) == 4  # one run asked again, no other
        assert "a median of 83000 would also fit" in agent.calls[1]["prompt"]
        assert "medians 8.3e+04/8.8e+04/8.2e+04" in capsys.readouterr().out

    def test_the_same_numbers_a_second_time_are_kept(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: Any
    ) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(self.numeric(11, 45, 83, 118, 147)),
            fenced(self.numeric(11, 45, 83, 118, 147)),
            fenced(self.numeric(12000, 50000, 88000, 120000, 152000)),
            fenced(self.numeric(8000, 45000, 82000, 115000, 145000)),
        ], question=self.JOBS_Q)
        assert ok and record is not None and len(agent.calls) == 4
        assert "medians 83/8.8e+04/8.2e+04" in capsys.readouterr().out

    @pytest.mark.parametrize(("scaling", "values"), [
        ({"range_min": -29500.0, "range_max": 170500.0}, (11000, 45000, 83000, 118000, 147000)),
        ({"range_min": -0.5, "range_max": 9.5}, (3.9, 3.95, 4, 4.05, 4.1)),  # sure of one outcome
        ({"range_min": 0.0, "range_max": 1e6, "zero_point": -10.0}, (11, 45, 83, 118, 147)),
    ])
    def test_a_narrow_or_ordinary_answer_is_not_questioned(self, scaling, values) -> None:
        question = {**self.JOBS_Q, "scaling": scaling}
        assert run_bot.unit_slip(self.numeric(*values), question) is None

    def test_three_numeric_runs_pool_by_quantile_mean(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(self.numeric(10, 20, 30, 40, 50,
                                p_above_upper=0.1, reasoning="researched")),
            fenced(self.numeric(20, 30, 40, 50, 60)),
            fenced(self.numeric(30, 40, 50, 60, 70, p_above_upper=0.2)),
        ], question=self.NUMERIC_Q)
        assert ok and record is not None
        assert len(agent.calls) == 3
        # per-key arithmetic mean of the three runs
        assert record["percentiles"] == self.pcts(20, 30, 40, 50, 60)
        # the single-run counterfactual is the FIRST run's own set, journaled verbatim
        assert record["percentiles_run1"] == self.pcts(10, 20, 30, 40, 50)
        assert record["run_percentiles"] == [
            self.pcts(10, 20, 30, 40, 50),
            self.pcts(20, 30, 40, 50, 60),
            self.pcts(30, 40, 50, 60, 70),
        ]
        # a run that declared no escape mass counts as 0.01
        assert record["run_escapes"] == [[None, 0.1], [None, None], [None, 0.2]]
        assert record["p_above_upper"] == pytest.approx(0.31 / 3)
        assert record["aggregation"] == "quantile_mean(angles=P,P,P)"
        assert record["reasoning"].splitlines()[0] == (
            "[pooled 3 independent research runs (angles P,P,P): medians 30/40/50 -> 40; "
            "the narrative below is the P-angle run's own view]"
        )
        assert record["reasoning"].splitlines()[1] == "researched"
        # the CDF that would be submitted is built from the POOLED percentiles
        assert record["submitted_cdf"] == percentiles_to_cdf(
            self.pcts(20, 30, 40, 50, 60), 0.0, 200.0,
            lower_open=False, upper_open=True, zero_point=None, cdf_size=201,
            p_below_lower=None, p_above_upper=record["p_above_upper"],
            interpolation="pchip",
        )

    def test_a_zero_past_the_closed_end_is_not_averaged_with_silent_runs(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Trial of 2026-12-24 (46848): a run said 0 past a closed end. True, but it was
        # refused, and averaged with two silent runs it would have become 0.0067.
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(self.numeric(10, 20, 30, 40, 50, p_below_lower=0, p_above_upper=0.1)),
            fenced(self.numeric(20, 30, 40, 50, 60)),
            fenced(self.numeric(30, 40, 50, 60, 70)),
        ], question=self.NUMERIC_Q)
        assert ok and record is not None
        assert len(agent.calls) == 3  # nothing was sent back for repair
        assert record["run_escapes"] == [[None, 0.1], [None, None], [None, None]]
        assert record.get("p_below_lower") is None
        assert record["submitted_cdf"][0] == 0.0

    def test_log_scaled_question_pools_in_log_space(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(self.numeric(20, 50, 100, 200, 500)),
            fenced(self.numeric(200, 500, 1000, 2000, 5000)),
            "AGENT_FAILURE", "AGENT_FAILURE",
        ], question=self.LOG_Q)
        assert ok and record is not None
        # geometric, not arithmetic: sqrt(100 * 1000) = 316.2, not the linear mean 550
        assert record["percentiles"]["50"] == pytest.approx(316.2277, rel=1e-4)
        assert record["percentiles"]["10"] == pytest.approx(63.2455, rel=1e-4)
        assert record["aggregation"] == "quantile_mean(angles=P,P)"
        assert record["percentiles_run1"] == self.pcts(20, 50, 100, 200, 500)

    def test_mc_runs_pool_by_geometric_mean(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        runs = [{"A": 0.6, "B": 0.3, "C": 0.1},
                {"A": 0.5, "B": 0.3, "C": 0.2},
                {"A": 0.7, "B": 0.2, "C": 0.1}]
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced({"probabilities": runs[0], "reasoning": "x", "sources": [],
                    "dossier": "- fact A (src, 2026)"}),
            fenced({"probabilities": runs[1], "reasoning": "x", "sources": []}),
            fenced({"probabilities": runs[2], "reasoning": "x", "sources": []}),
        ], question=self.MC_Q)
        assert ok and record is not None
        expected = pool_mc(runs)
        assert record["probabilities"] == [pytest.approx(expected[o]) for o in "ABC"]
        assert sum(record["probabilities"]) == pytest.approx(1.0)
        assert record["probabilities_run1"] == runs[0]
        assert record["run_probabilities"] == runs
        assert record["aggregation"] == "geo_mean_mc(angles=P,P,P)"
        assert record["reasoning"].startswith(
            "[pooled 3 independent research runs (angles P,P,P): 'A' ")

    def test_one_mc_run_cannot_outvote_two_with_a_near_zero(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        runs = [{"A": 0.8, "B": 0.1, "C": 0.1}, {"A": 0.8, "B": 0.1, "C": 0.1},
                {"A": 0.0000001, "B": 0.9999998, "C": 0.0000001}]
        _, record, ok = run(monkeypatch, tmp_path, [
            fenced({"probabilities": r, "reasoning": "x", "sources": []}) for r in runs
        ], question=self.MC_Q)
        assert ok and record is not None
        assert record["probabilities"][0] > 0.2  # was 0.03
        assert record["run_probabilities"] == runs

    def test_a_run_that_fails_validation_is_dropped_from_the_pool(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # The middle run answers with non-monotone percentiles on BOTH attempts: it never
        # enters the pool, and the other two pool without it (never a failed question).
        broken = {"percentiles": {"10": 90.0, "25": 20.0, "50": 30.0, "75": 40.0,
                                  "90": 50.0}, "reasoning": "x", "sources": []}
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(self.numeric(10, 20, 30, 40, 50)),
            fenced(broken), fenced(broken),
            fenced(self.numeric(30, 40, 50, 60, 70)),
        ], question=self.NUMERIC_Q)
        assert ok and record is not None
        assert len(record["run_percentiles"]) == 2
        assert record["percentiles"] == self.pcts(20, 30, 40, 50, 60)
        assert record["aggregation"] == "quantile_mean(angles=P,P)"

    def test_collapsed_continuous_ensemble_is_marked_single_run(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(self.numeric(10, 20, 30, 40, 50)),
            "AGENT_FAILURE", "AGENT_FAILURE", "AGENT_FAILURE", "AGENT_FAILURE",
        ], question=self.NUMERIC_Q)
        assert ok and record is not None
        assert record["aggregation"] == "single_run(of 3 intended)"
        # nothing was pooled, so no pooling provenance is journaled at all
        assert record["percentiles"] == self.pcts(10, 20, 30, 40, 50)
        assert "percentiles_run1" not in record
        assert "run_percentiles" not in record and "run_escapes" not in record

    def test_single_run_tier_journals_no_pooling_fields(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _, record, ok = run(
            monkeypatch, tmp_path, [fenced(self.numeric(10, 20, 30, 40, 50))],
            config=config_with_tiers({"low": {"draws": 1, "searches": 1, "runs": 1}}),
            effort="low", question=self.NUMERIC_Q,
        )
        assert ok and record is not None
        assert record.get("aggregation") is None
        assert "percentiles_run1" not in record and "run_percentiles" not in record


class TestAngleModeNonBinary:
    """Angle mode (independent full-research runs, one per angle) is not binary-only:
    production runs Angle P replicates on every type and pools them per type."""

    ANGLES = config_with_tiers(
        {"medium": {"draws": 5, "searches": 5, "runs": 3, "run_angles": ["P", "P", "P"]}}
    )

    def test_numeric_angle_runs_pool_and_name_their_angles(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        numeric = TestNonBinaryPooling.numeric
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced(numeric(10, 20, 30, 40, 50, reasoning="angle P one")),
            fenced(numeric(20, 30, 40, 50, 60)),
            fenced(numeric(30, 40, 50, 60, 70)),
        ], config=self.ANGLES, question=TestNonBinaryPooling.NUMERIC_Q)
        assert ok and record is not None
        assert len(agent.calls) == 3
        # every angle run is a full-research run: no dossier is asked of any of them
        assert all("Dossier (multi-run mode" not in (c["system"] or "") for c in agent.calls)
        assert all("## Angle P" in (c["system"] or "") for c in agent.calls)
        # the multi-run tier line asks for the shape THIS type can actually produce
        assert "produce ONE final percentile set" in (agent.calls[0]["system"] or "")
        assert record["percentiles"] == TestNonBinaryPooling.pcts(20, 30, 40, 50, 60)
        assert record["percentiles_run1"] == TestNonBinaryPooling.pcts(10, 20, 30, 40, 50)
        assert record["aggregation"] == "quantile_mean(angles=P,P,P)"
        assert record["reasoning"].splitlines()[0] == (
            "[pooled 3 independent research runs (angles P,P,P): medians 30/40/50 -> 40; "
            "the narrative below is the P-angle run's own view]"
        )

    def test_mc_angle_runs_pool_by_option(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        runs = [{"A": 0.6, "B": 0.3, "C": 0.1},
                {"A": 0.5, "B": 0.3, "C": 0.2},
                {"A": 0.7, "B": 0.2, "C": 0.1}]
        agent, record, ok = run(monkeypatch, tmp_path, [
            fenced({"probabilities": r, "reasoning": "x", "sources": []}) for r in runs
        ], config=self.ANGLES, question=TestNonBinaryPooling.MC_Q)
        assert ok and record is not None
        expected = pool_mc(runs)
        assert record["probabilities"] == [pytest.approx(expected[o]) for o in "ABC"]
        assert record["probabilities_run1"] == runs[0]
        assert record["aggregation"] == "geo_mean_mc(angles=P,P,P)"

    def test_angle_research_runs_get_the_research_advice(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        config = config_with_tiers({"medium": {
            "draws": 5, "searches": 5, "runs": 3, "min_sources": 1,
            "run_angles": ["P", "P"],
        }})
        payload = {
            "percentiles": TestNonBinaryPooling.pcts(10, 20, 30, 40, 50),
            "reasoning": "x", "sources": ["https://example.com/a"],
            "reference_class": "class R", "base_rate": 30.0,
            "dispersion_90_10": 40.0, "dispersion_basis": "SD 15.6 x 2.56",
        }
        agent, record, ok = run(monkeypatch, tmp_path, [fenced(payload), fenced(payload)],
                                config=config, question=TestNonBinaryPooling.NUMERIC_Q)
        assert ok and record is not None
        assert "## Reference class" in (agent.calls[0]["system"] or "")
        assert "## Sources" in (agent.calls[0]["system"] or "")
        # the dispersion fields journaled stay the research (first) run's own
        assert record["dispersion_90_10"] == 40.0
        assert record["aggregation"] == "quantile_mean(angles=P,P)"


class TestLiveSubmission:
    """dry_run=False — the branch the tournament actually exercises (the review fleet
    found it had never once run under test). The invariant throughout: the public
    preregistration journal records exactly the numbers the platform received."""

    LOW = {"low": {"draws": 1, "searches": 1, "runs": 1}}

    @pytest.mark.parametrize("answer, sent", [
        (0.998, 0.998), (0.004, 0.004), (0.9999, 0.999), (0.0001, 0.001)])
    def test_binary_is_submitted_as_given_within_the_platform_band(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: float, sent: float
    ) -> None:
        client = SubmitCaptureClient()
        agent, record, ok = run(
            monkeypatch, tmp_path,
            [fenced({"probability": answer, "reasoning": "x", "sources": []})],
            config=config_with_tiers(self.LOW), effort="low",
            dry_run=False, client=client,
        )
        assert ok
        kind, submitted = client.submitted[0]
        assert kind == "binary"
        assert submitted == pytest.approx(sent)
        assert record is not None and record["probability"] == pytest.approx(sent)
        assert receipt(tmp_path, record)["values_sha256"] == values_digest(submitted)

    def test_mc_normalized_before_the_record_and_identical_at_submit(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        mc_question = {**QUESTION, "type": "multiple_choice", "options": ["A", "B"]}
        client = SubmitCaptureClient()
        agent, record, ok = run(
            monkeypatch, tmp_path,
            [fenced({"probabilities": {"A": 0.999, "B": 0.0},
                     "reasoning": "x", "sources": []})],
            config=config_with_tiers(self.LOW), effort="low",
            question=mc_question, dry_run=False, client=client,
        )
        assert ok
        kind, submitted = client.submitted[0]
        assert kind == "mc"
        assert submitted["B"] == pytest.approx(0.001)  # floored into the API band
        assert sum(submitted.values()) == pytest.approx(1.0)
        assert record is not None
        assert record["probabilities"] == [pytest.approx(v)
                                           for v in (submitted["A"], submitted["B"])]
        assert receipt(tmp_path, record)["values_sha256"] == values_digest(submitted)

    def test_discrete_submits_a_cdf_sized_by_outcome_count(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        question = {
            **QUESTION, "type": "discrete", "inbound_outcome_count": 100,
            "scaling": {"range_min": 0.0, "range_max": 100.0, "zero_point": None},
            "open_lower_bound": False, "open_upper_bound": False,
        }
        client = SubmitCaptureClient()
        agent, record, ok = run(
            monkeypatch, tmp_path,
            [fenced({"percentiles": {"10": 5.0, "25": 20.0, "50": 50.0,
                                     "75": 75.0, "90": 95.0},
                     "reasoning": "x", "sources": []})],
            config=config_with_tiers(self.LOW), effort="low",
            question=question, dry_run=False, client=client,
        )
        assert ok
        kind, cdf = client.submitted[0]
        assert kind == "cdf"
        assert len(cdf) == 101  # inbound_outcome_count + 1
        assert all(b >= a for a, b in zip(cdf, cdf[1:], strict=False))

    def test_continuous_record_captures_the_submitted_cdf_and_scaling(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # A percentiles-only journal row can't be rebuilt into the object Metaculus scored,
        # so the record must carry the exact CDF submitted AND the scaling it was built
        # against (v0.4.12). The journaled CDF is byte-identical to what the platform got.
        question = {
            **QUESTION, "type": "numeric",
            "scaling": {"range_min": 0.0, "range_max": 100.0, "zero_point": None},
            "open_lower_bound": False, "open_upper_bound": True,
        }
        client = SubmitCaptureClient()
        agent, record, ok = run(
            monkeypatch, tmp_path,
            [fenced({"percentiles": {"10": 5.0, "25": 20.0, "50": 50.0,
                                     "75": 75.0, "90": 95.0},
                     "reasoning": "x", "sources": []})],
            config=config_with_tiers(self.LOW), effort="low",
            question=question, dry_run=False, client=client,
        )
        assert ok and record is not None
        kind, cdf = client.submitted[0]
        assert kind == "cdf"
        assert record["submitted_cdf"] == cdf
        assert receipt(tmp_path, record)["values_sha256"] == values_digest(cdf)
        assert len(record["submitted_cdf"]) == 201
        assert record["scaling"] == {
            "range_min": 0.0, "range_max": 100.0, "zero_point": None,
            "lower_open": False, "upper_open": True, "cdf_size": 201,
            # v0.4.25: the interpolation that shipped is journaled so post-hoc rebuilds
            # reconstruct the exact submitted object (pre-0.4.25 rows lack the key = linear).
            "interpolation": "pchip",
        }

    def test_binary_record_has_no_cdf_or_scaling(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # The provenance fields are continuous-only — absent (dropped as None) on a binary.
        client = SubmitCaptureClient()
        _, record, ok = run(
            monkeypatch, tmp_path,
            [fenced({"probability": 0.4, "reasoning": "x", "sources": []})],
            config=config_with_tiers(self.LOW), effort="low",
            dry_run=False, client=client,
        )
        assert ok and record is not None
        assert "submitted_cdf" not in record
        assert "scaling" not in record

    def test_comment_failure_never_fails_the_question(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        client = SubmitCaptureClient(comment_error=True)
        agent, record, ok = run(
            monkeypatch, tmp_path,
            [fenced({"probability": 0.4, "reasoning": "why", "sources": []})],
            config=config_with_tiers(self.LOW), effort="low",
            dry_run=False, client=client, comment=True,
        )
        assert ok  # forecast submitted; the comment is cosmetic
        assert client.submitted and client.comments == []
        assert record and receipt(tmp_path, record)["state"] == "acknowledged"

    def test_receipt_comes_after_preregistration_and_only_after_success(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        submitted = []

        class Client(SubmitCaptureClient):
            def submit_binary(self, question_id, probability):
                submitted.append((tmp_path / "j.jsonl").read_bytes())
                monkeypatch.setattr(run_bot, "_utc_now", lambda: "2026-11-30T09:00:01+00:00")

        monkeypatch.setitem(POST, "projects", {
            "question_series": [{"id": 33204}], "tournament": [{"id": 7}, {"id": 7}],
            "category": [{"id": 999}],
        })
        q = {**QUESTION, "spot_scoring_time": "2026-11-30T09:00:00Z"}
        _, record, ok = run(monkeypatch, tmp_path, [fenced(RESEARCH)] * 3,
                            question=q, client=Client(), dry_run=False)
        assert ok and record
        assert submitted == [(tmp_path / "j.jsonl").read_bytes()]
        assert receipt(tmp_path, record) == {
            "state": "acknowledged", "response_at": "2026-11-30T09:00:01+00:00",
            "values_sha256": values_digest(record["probability"]),
            "project_ids": [7, 33204], "spot_scoring_time": "2026-11-30T09:00:00+00:00",
        }

    def test_no_receipt_on_dry_run_or_ambiguous_timeout(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        class Client(SubmitCaptureClient):
            def submit_binary(self, question_id, probability):
                raise TimeoutError("no response")

        _, record, ok = run(monkeypatch, tmp_path, [fenced(RESEARCH)] * 3, client=Client())
        assert ok and record and receipt(tmp_path, record) == {"state": "dry_run"}
        with pytest.raises(TimeoutError, match="no response"):
            run(monkeypatch, tmp_path, [fenced(RESEARCH)] * 3, client=Client(), dry_run=False)
        last = json.loads((tmp_path / "j.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        assert receipt(tmp_path, last) == {"state": "unconfirmed"}

    def test_receipt_or_trace_error_cannot_trigger_a_second_submission(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        def broken_trace(*_args):
            raise OSError("disk full")

        monkeypatch.setattr(run_bot, "write_trace", broken_trace)
        monkeypatch.setitem(POST, "projects", ["malformed"])
        client = SubmitCaptureClient()
        _, _, ok = run(monkeypatch, tmp_path, [fenced(RESEARCH)] * 3,
                       client=client, dry_run=False)
        assert ok and len(client.submitted) == 1


class TestFailureLedger:
    """Per-question backoff for the hourly cron: question-content failures count,
    infra failures (auth outage, session limit) must not poison the ledger."""

    LOW = {"low": {"draws": 1, "searches": 1, "runs": 1}}

    @pytest.mark.parametrize("provider_first", [True, False])
    def test_mixed_failures_fall_back_in_either_order(self, monkeypatch, tmp_path, provider_first):
        bad, down = ["invalid"] * 4, ["AGENT_FAILURE"] * 2
        agent, _, ok = run(monkeypatch, tmp_path, down + bad if provider_first else bad + down)
        assert not ok and agent.final_infra == 1
        assert not (tmp_path / "failures.jsonl").exists()

    def test_rejected_login_alerts_even_when_a_run_survives(self, monkeypatch, tmp_path):
        alerts = []
        monkeypatch.setattr(run_bot, "_AUTH_ALERTED", set())
        monkeypatch.setattr(run_bot, "ops_alert", alerts.append)
        agent, _, ok = run(monkeypatch, tmp_path, [fenced(RESEARCH)] + ["AUTH_FAILURE"] * 4,
                           parallel_runs=3)
        assert ok and agent.final_infra == 0
        assert len(alerts) == 1 and "401" in alerts[0]

    def test_invalid_payload_after_agent_reply_is_ledgered(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        bad = fenced({"probability": 7.3, "reasoning": "x", "sources": []})
        agent, record, ok = run(monkeypatch, tmp_path, [bad, bad],
                                config=config_with_tiers(self.LOW), effort="low")
        assert not ok and record is None
        entries = [json.loads(line) for line in
                   (tmp_path / "failures.jsonl").read_text(encoding="utf-8").splitlines()]
        assert entries[0]["question_id"] == QUESTION["id"]
        assert "probability" in entries[0]["error"]

    def test_infra_failure_is_not_ledgered(self, monkeypatch: pytest.MonkeyPatch,
                                           tmp_path: Path) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, ["AGENT_FAILURE"] * 6)
        assert not ok
        assert not (tmp_path / "failures.jsonl").exists()
        # ...but it IS counted as a provider failure: main() exits EXIT_PROVIDER_FAILURE
        # on it, which is what triggers bot.yml's OpenRouter fallback.
        assert agent.final_infra == 1

    def test_provider_error_after_a_reply_is_still_a_provider_failure(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Quota runs out on the repair retry: the model DID answer once, but the question
        # failed because of the provider — fall back, don't strike the ledger.
        bad = fenced({"probability": 7.3, "reasoning": "x", "sources": []})
        agent, record, ok = run(monkeypatch, tmp_path, [bad, "AGENT_FAILURE"],
                                config=config_with_tiers(self.LOW), effort="low")
        assert not ok
        assert agent.final_infra == 1
        assert not (tmp_path / "failures.jsonl").exists()

    def test_hanging_provider_is_a_provider_failure(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Every call times out: fall back (exit 75), never strike the ledger.
        agent, record, ok = run(monkeypatch, tmp_path, ["AGENT_TIMEOUT"] * 6,
                                config=config_with_tiers(self.LOW), effort="low")
        assert not ok
        assert agent.final_infra == 1
        assert not (tmp_path / "failures.jsonl").exists()

    def test_question_level_failure_is_not_a_provider_failure(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        bad = fenced({"probability": 7.3, "reasoning": "x", "sources": []})
        agent, record, ok = run(monkeypatch, tmp_path, [bad, bad],
                                config=config_with_tiers(self.LOW), effort="low")
        assert not ok
        assert agent.final_infra == 0  # another provider would fail it the same way

    def test_deadline_already_passed_skips_without_calls_or_ledger(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [fenced(RESEARCH)],
                                deadline=time.monotonic() - 1)
        assert not ok and record is None
        assert agent.calls == []  # the clock ran out — no agent spend
        assert not (tmp_path / "failures.jsonl").exists()

    def test_recent_failure_counts_respects_window_and_garbage(self, tmp_path: Path) -> None:
        path = tmp_path / "failures.jsonl"
        for _ in range(3):
            run_bot.record_failure(path, 42, "boom")
        with path.open("a", encoding="utf-8") as fh:
            fh.write('{"question_id": 42, "at": "2020-01-01T00:00:00+00:00"}\n')
            fh.write("not json at all\n")
            fh.write('{"at": "2026-07-06T00:00:00+00:00"}\n')  # no id -> ignored
        counts = run_bot.recent_failure_counts(path)
        assert counts == {42: 3}  # the 2020 entry aged out; garbage ignored

    def test_bad_id_and_torn_utf8_do_not_hide_good_entries(self, tmp_path: Path) -> None:
        path = tmp_path / "failures.jsonl"
        run_bot.record_failure(path, 1, "first")
        with path.open("ab") as fh:
            fh.write(b'{"error":"\xe2\x82\n')
        for bad in ([], {}, True):
            run_bot.record_failure(path, bad, "malformed id")
        run_bot.record_failure(path, 2, "second")
        assert run_bot.recent_failure_counts(path) == {1: 1, 2: 1}


class ListClient:
    """main()-level stub: a fixed post list, no already-forecasted state."""

    def __init__(self, posts: list[dict[str, Any]]) -> None:
        self._posts = posts

    def open_posts(self, tournament: str, *, limit: int = 100) -> list[dict[str, Any]]:
        return self._posts

    def post_detail(self, post_id: int) -> dict[str, Any]:
        return next(p for p in self._posts if p.get("id") == post_id)

    questions_of = staticmethod(run_bot.MetaculusClient.questions_of)
    already_forecasted = staticmethod(run_bot.MetaculusClient.already_forecasted)
    my_forecast_age_hours = staticmethod(run_bot.MetaculusClient.my_forecast_age_hours)

    def community_prediction(self, question: dict[str, Any]) -> None:
        return None


def run_main(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
             posts: list[dict[str, Any]],
             extra: list[str] | None = None) -> tuple[int, list[Any]]:
    forecasted: list[Any] = []
    monkeypatch.setattr(run_bot, "MetaculusClient", lambda: ListClient(posts))

    def fake_forecast(client: Any, post: Any, question: Any, args: Any, config: Any,
                      journal: Any, spent: Any = None, deadline: Any = None) -> bool:
        forecasted.append(question.get("id"))
        return True

    monkeypatch.setattr(run_bot, "forecast_question", fake_forecast)
    code = run_bot.main(["--tournament", "t", "--dry-run",
                         "--journal", str(tmp_path / "j.jsonl")] + (extra or []))
    return code, forecasted


class TestRefreshGate:
    """--refresh-hours (v0.4.9): standing forecasts re-forecast only past a minimum age,
    and always AFTER never-forecasted questions — fresh coverage beats churn, and the
    10-minute cron must not re-spend on the same question every tick."""

    @staticmethod
    def posts(stale_age_h: float) -> list[dict[str, Any]]:
        stale_stamp = time.time() - stale_age_h * 3600
        return [
            # standing forecast, closes SOONEST — would win on close time alone
            {"id": 1, "scheduled_close_time": "2030-08-01T00:00:00Z",
             "question": {"id": 11, "type": "binary", "title": "stale", "status": "open",
                          "scheduled_close_time": "2030-08-01T00:00:00Z",
                          "my_forecasts": {"latest": {"start_time": stale_stamp}}}},
            # never forecast, closes later — must still be forecast FIRST
            {"id": 2, "scheduled_close_time": "2030-09-01T00:00:00Z",
             "question": {"id": 12, "type": "binary", "title": "new", "status": "open",
                          "scheduled_close_time": "2030-09-01T00:00:00Z"}},
        ]

    def test_default_never_reforecasts(self, monkeypatch: pytest.MonkeyPatch,
                                       tmp_path: Path) -> None:
        code, forecasted = run_main(monkeypatch, tmp_path, self.posts(stale_age_h=100))
        assert code == 0 and forecasted == [12]

    def test_fresh_forecast_is_not_stale_enough(self, monkeypatch: pytest.MonkeyPatch,
                                                tmp_path: Path) -> None:
        code, forecasted = run_main(monkeypatch, tmp_path, self.posts(stale_age_h=2),
                                    extra=["--refresh-hours", "24"])
        assert code == 0 and forecasted == [12]

    def test_stale_forecast_refreshes_after_new_questions(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        code, forecasted = run_main(monkeypatch, tmp_path, self.posts(stale_age_h=100),
                                    extra=["--refresh-hours", "24"])
        assert code == 0
        # the stale question closes sooner, but the never-forecasted one still leads
        assert forecasted == [12, 11]


class TestMainPrefilters:
    """Structurally unforecastable questions must be skipped BEFORE any agent spend —
    and as skips, not failures: a nonzero exit re-runs the batch on the paid fallback."""

    def test_unsupported_closed_and_unbounded_are_skipped_free(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        posts = [
            {"id": 1, "question": {"id": 11, "type": "binary", "title": "ok",
                                   "status": "open"}},
            {"id": 2, "question": {"id": 12, "type": "conditional", "title": "odd type"}},
            {"id": 3, "question": {"id": 13, "type": "binary", "title": "closed sub-q",
                                   "status": "closed"}},
            {"id": 4, "question": {"id": 14, "type": "numeric", "title": "no bounds",
                                   "scaling": {}}},
        ]
        code, forecasted = run_main(monkeypatch, tmp_path, posts)
        assert code == 0
        assert forecasted == [11]

    def test_post_backtests_a_closed_question_in_dry_run(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # --post targets one post via post_detail and bypasses the open-status /
        # already-forecasted filters, so a CLOSED question (the q44378 backtest case) is
        # forecast; it must force dry-run so the closed target is never submitted to.
        posts = [{"id": 99, "question": {"id": 44378, "type": "binary",
                                         "title": "closed backtest target",
                                         "status": "closed"}}]
        forecasted: list[Any] = []
        seen_args: dict[str, Any] = {}
        monkeypatch.setattr(run_bot, "MetaculusClient", lambda: ListClient(posts))

        def fake_forecast(client, post, question, args, config, journal,
                          spent=None, deadline=None):
            forecasted.append(question.get("id"))
            seen_args["dry_run"] = args.dry_run
            return True

        monkeypatch.setattr(run_bot, "forecast_question", fake_forecast)
        code = run_bot.main(["--post", "99", "--journal", str(tmp_path / "j.jsonl")])
        assert code == 0
        assert forecasted == [44378]      # closed question forecast anyway
        assert seen_args["dry_run"] is True  # never submits

    def test_backoff_after_repeated_failures(self, monkeypatch: pytest.MonkeyPatch,
                                             tmp_path: Path) -> None:
        ledger = tmp_path / "failures.jsonl"
        for _ in range(run_bot.MAX_QUESTION_FAILURES):
            run_bot.record_failure(ledger, 11, "still failing")
        posts = [
            {"id": 1, "question": {"id": 11, "type": "binary", "title": "flaky"}},
            {"id": 2, "question": {"id": 15, "type": "binary", "title": "fresh"}},
        ]
        code, forecasted = run_main(monkeypatch, tmp_path, posts)
        assert code == 0
        assert forecasted == [15]

    @pytest.mark.parametrize("standing", [False, True])
    def test_a_question_without_a_forecast_is_retried_within_hours(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, standing: bool,
    ) -> None:
        # q46188 failed three times in 20 minutes, was left alone for a day, and closed.
        at = (datetime.now(UTC) - timedelta(hours=4)).isoformat()
        (tmp_path / "failures.jsonl").write_text(
            f'{{"question_id": 11, "at": "{at}"}}\n' * run_bot.MAX_QUESTION_FAILURES,
            encoding="utf-8")
        question: dict[str, Any] = {"id": 11, "type": "binary", "title": "flaky"}
        if standing:
            question["my_forecasts"] = {"latest": {"start_time": time.time() - 90 * 3600}}
        code, forecasted = run_main(monkeypatch, tmp_path, [{"id": 1, "question": question}],
                                    extra=["--refresh-hours", "48"])
        assert code == 0
        assert forecasted == ([] if standing else [11])

    def test_unavailable_failure_ledger_does_not_abort_batch(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys,
    ) -> None:
        (tmp_path / "failures.jsonl").mkdir()  # unavailable for both read and append
        posts = [{"id": i, "question": {"id": i, "type": "binary"}} for i in (1, 2)]
        client = ListClient(posts)
        monkeypatch.setattr(run_bot, "MetaculusClient", lambda: client)
        attempted = []

        def forecast(_client, _post, question, *_args):
            attempted.append(question["id"])
            if question["id"] == 1:
                raise ValueError("bad question")
            return True

        monkeypatch.setattr(run_bot, "forecast_question", forecast)
        code = run_bot.main(["--tournament", "t", "--dry-run",
                             "--journal", str(tmp_path / "j.jsonl")])
        assert code == 1 and attempted == [1, 2]
        out = capsys.readouterr().out
        assert "could not read failure ledger" in out and "failure ledger write failed" in out
        assert "forecast 1 question(s), 1 failed" in out

    def test_live_run_without_metaculus_token_fails_before_any_spend(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.delenv("METACULUS_TOKEN", raising=False)
        code = run_bot.main(["--tournament", "t",
                             "--journal", str(tmp_path / "j.jsonl")])
        assert code == 1


class TestPayloadValidation:
    MC_Q = {**QUESTION, "type": "multiple_choice", "options": ["A", "B"]}

    def test_extra_option_key_is_an_error_not_an_api_400(self) -> None:
        errors = run_bot.validate_payload(
            {"probabilities": {"A": 0.5, "B": 0.4, "C": 0.1}}, self.MC_Q)
        assert errors and "unknown options" in errors[0]

    def test_non_numeric_option_probability_is_an_error_not_a_crash(self) -> None:
        # An exception here would skip the repair retry and fail a fixable payload.
        errors = run_bot.validate_payload(
            {"probabilities": {"A": "likely", "B": 0.4}}, self.MC_Q)
        assert errors == ["every option probability must be a number"]

    def test_non_numeric_percentile_is_an_error_not_a_crash(self) -> None:
        q = {**QUESTION, "type": "numeric",
             "scaling": {"range_min": 0.0, "range_max": 10.0}}
        errors = run_bot.validate_payload({"percentiles": {"50": "five"}}, q)
        assert errors == ["every percentile value must be a number"]

    # --- declared escape mass (v0.4.23) ------------------------------------------------
    NUMERIC_Q = {**QUESTION, "type": "numeric",
                 "scaling": {"range_min": 0.0, "range_max": 100.0},
                 "open_lower_bound": True, "open_upper_bound": False}
    PCTS = {"percentiles": {"10": 10.0, "25": 25.0, "50": 50.0, "75": 75.0, "90": 90.0}}

    @pytest.mark.parametrize("value", [True, False])
    def test_booleans_are_repairable_number_errors(self, value: bool) -> None:
        q = {**self.NUMERIC_Q, "open_upper_bound": True,
             "scaling": {"range_min": -1.0, "range_max": 100.0}}
        for name in ("p_below_lower", "p_above_upper"):
            assert run_bot.validate_payload({**self.PCTS, name: value}, q)
        pcts = {**self.PCTS["percentiles"], "10": value}
        assert run_bot.validate_payload({"percentiles": pcts}, q)
        probs = {"A": value, "B": 1 - int(value)}
        assert run_bot.validate_payload({"probabilities": probs}, self.MC_Q)
        assert run_bot.validate_payload({"probability": value}, {"type": "binary"})

    def test_escape_mass_on_an_open_bound_is_accepted(self) -> None:
        assert run_bot.validate_payload({**self.PCTS, "p_below_lower": 0.13},
                                        self.NUMERIC_Q) == []

    def test_escape_mass_on_a_closed_bound_is_repairable_feedback(self) -> None:
        errors = run_bot.validate_payload({**self.PCTS, "p_above_upper": 0.13},
                                          self.NUMERIC_Q)
        assert errors and "only valid when the upper bound is OPEN" in errors[0]

    def test_zero_past_a_closed_bound_is_accepted(self) -> None:
        assert run_bot.validate_payload({**self.PCTS, "p_above_upper": 0.0},
                                        self.NUMERIC_Q) == []

    def test_out_of_range_escape_mass_is_rejected(self) -> None:
        errors = run_bot.validate_payload({**self.PCTS, "p_below_lower": 13},
                                          self.NUMERIC_Q)
        assert errors and "must be a fraction" in errors[0]

    def test_most_of_the_mass_may_sit_outside_the_range(self) -> None:
        # q46181, q46410, q46570: runs wanted 0.55-0.72 outside, were held at 0.50, and the
        # outcome landed outside.
        assert run_bot.validate_payload({**self.PCTS, "p_below_lower": 0.9},
                                        self.NUMERIC_Q) == []

    def test_non_numeric_escape_mass_is_an_error_not_a_crash(self) -> None:
        errors = run_bot.validate_payload({**self.PCTS, "p_below_lower": "a lot"},
                                          self.NUMERIC_Q)
        assert errors == ["p_below_lower must be a number, got 'a lot'"]

    def test_omitting_escape_mass_stays_valid(self) -> None:
        assert run_bot.validate_payload(self.PCTS, self.NUMERIC_Q) == []


class TestEscapeMassBrief:
    """The Bounds block has to ASK for the escape probability — that is the elicitation
    change the -195.6 misses (BMEX q45012, bluetongue q44967) actually needed."""

    NUMERIC_Q = {**QUESTION, "type": "numeric",
                 "scaling": {"range_min": 0.0, "range_max": 100.0, "zero_point": None},
                 "open_lower_bound": True, "open_upper_bound": True}

    def test_bounds_block_asks_for_the_escape_probability(self) -> None:
        brief = run_bot.build_brief({}, self.NUMERIC_Q, None)
        assert "## Bounds" in brief
        assert "p_below_lower" in brief and "p_above_upper" in brief
        assert "CONDITIONAL on landing inside" in brief

    def test_binary_brief_says_nothing_about_bounds(self) -> None:
        assert "p_below_lower" not in run_bot.build_brief({}, QUESTION, None)

    def test_contract_offers_the_fields_to_the_numeric_forecaster(self) -> None:
        assert "p_above_upper" in run_bot.CONTRACT


def _open_post(pid: int, close: str = "2030-01-01T00:00:00Z") -> dict[str, Any]:
    return {"id": pid, "scheduled_close_time": close,
            "question": {"id": pid * 10, "type": "binary", "title": f"q{pid}",
                         "status": "open", "scheduled_close_time": close}}


class TestMainOpsExits:
    """Exit paths added after the 2026-09-21 outage audits."""

    def test_minibench_400_reports_failure_after_forecasting_other_questions(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        def listing(self, tournament, *, limit):
            if tournament == "minibench":
                raise run_bot.MetaculusError("GET /posts/ -> HTTP 400: bad parameter")
            return self._posts

        monkeypatch.setattr(ListClient, "open_posts", listing)
        code, forecasted = run_main(monkeypatch, tmp_path, [_open_post(1)],
                                    ["--tournament", "minibench,season", "--no-discover"])
        assert code == 1 and forecasted == [10]

    def test_bad_discovery_entry_does_not_stop_configured_questions(self, monkeypatch, tmp_path):
        monkeypatch.setattr(ListClient, "tournaments", lambda self: [None], raising=False)
        assert run_main(monkeypatch, tmp_path, [_open_post(1)]) == (0, [10])

    def test_rejected_token_is_not_a_green_empty_tick(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        class DeadToken(ListClient):
            def open_posts(self, tournament: str, *, limit: int = 100) -> list[dict[str, Any]]:
                raise run_bot.MetaculusError("GET /posts/ -> HTTP 403: invalid token")

        monkeypatch.setattr(run_bot, "MetaculusClient", lambda: DeadToken([]))
        code = run_bot.main(["--tournament", "t", "--dry-run",
                             "--journal", str(tmp_path / "j.jsonl")])
        assert code == 2

    def test_missing_slug_stays_benign(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        class NoSuchSlug(ListClient):
            def open_posts(self, tournament: str, *, limit: int = 100) -> list[dict[str, Any]]:
                raise run_bot.MetaculusError("GET /posts/ -> HTTP 400: does not exist")

        monkeypatch.setattr(run_bot, "MetaculusClient", lambda: NoSuchSlug([]))
        code = run_bot.main(["--tournament", "t", "--dry-run",
                             "--journal", str(tmp_path / "j.jsonl")])
        assert code == 0

    def test_provider_streak_stops_early_and_exits_75(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        calls: list[Any] = []
        monkeypatch.setattr(run_bot, "MetaculusClient",
                            lambda: ListClient([_open_post(i) for i in range(1, 6)]))

        def dead_provider(client: Any, post: Any, question: Any, args: Any, config: Any,
                          journal: Any, spent: Any = None, deadline: Any = None) -> bool:
            calls.append(question["id"])
            spent["infra_failures"] = spent.get("infra_failures", 0) + 1
            return False

        monkeypatch.setattr(run_bot, "forecast_question", dead_provider)
        code = run_bot.main(["--tournament", "t", "--dry-run",
                             "--journal", str(tmp_path / "j.jsonl")])
        assert code == run_bot.EXIT_PROVIDER_FAILURE
        assert len(calls) == run_bot.PROVIDER_FAILURE_STREAK  # the rest left to the fallback

    def test_closed_since_tick_start_is_skipped(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        code, forecasted = run_main(monkeypatch, tmp_path, [
            _open_post(1, "2020-01-01T00:00:00Z"), _open_post(2)])
        assert forecasted == [20]

    def test_post_backtest_still_forecasts_a_closed_question(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        code, forecasted = run_main(monkeypatch, tmp_path,
                                    [_open_post(1, "2020-01-01T00:00:00Z")],
                                    extra=["--post", "1"])
        assert forecasted == [10]

    def test_urgent_question_ignores_the_ceiling(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from datetime import UTC, datetime, timedelta
        soon = (datetime.now(UTC) + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        seen: list[tuple[Any, float]] = []
        monkeypatch.setattr(run_bot, "MetaculusClient",
                            lambda: ListClient([_open_post(1, soon), _open_post(2, soon),
                                                _open_post(3)]))

        def pricey(client: Any, post: Any, question: Any, args: Any, config: Any,
                   journal: Any, spent: Any = None, deadline: Any = None) -> bool:
            seen.append((question["id"], args.budget))
            spent["usd"] += 5.0
            return True

        monkeypatch.setattr(run_bot, "forecast_question", pricey)
        alerts = tmp_path / "alerts.txt"
        monkeypatch.setenv("OPS_ALERTS_FILE", str(alerts))
        code = run_bot.main(["--tournament", "t", "--dry-run", "--budget", "4",
                             "--journal", str(tmp_path / "j.jsonl")])
        # both urgent questions ran past the $4 ceiling; the non-urgent one did not
        assert [qid for qid, _ in seen] == [10, 20]
        assert seen[1][1] == pytest.approx(5.0 + run_bot.URGENT_HEADROOM_USD)
        assert code == 0
        assert "waived" in alerts.read_text(encoding="utf-8")


def test_urgent_waiver_is_not_starved_by_earlier_reservations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A failed call earlier in the tick reserved budget it may never have spent. The
    # urgent allowance must sit ABOVE those reservations, or the metered remainder is <= 0.
    from datetime import UTC, datetime, timedelta
    soon = (datetime.now(UTC) + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    seen: list[tuple[Any, float, float]] = []
    monkeypatch.setattr(run_bot, "MetaculusClient",
                        lambda: ListClient([_open_post(1, soon), _open_post(2, soon)]))

    def reserving(client: Any, post: Any, question: Any, args: Any, config: Any,
                  journal: Any, spent: Any = None, deadline: Any = None) -> bool:
        seen.append((question["id"], args.budget, spent.get("reserved_usd", 0.0)))
        spent["usd"] += 1.0
        spent["reserved_usd"] = spent.get("reserved_usd", 0.0) + 6.0
        return True

    monkeypatch.setattr(run_bot, "forecast_question", reserving)
    run_bot.main(["--tournament", "t", "--dry-run", "--budget", "4",
                  "--journal", str(tmp_path / "j.jsonl")])
    # second urgent question: 1.0 spent + 6.0 reserved already committed
    _, budget, reserved = seen[1]
    assert reserved == pytest.approx(6.0)
    assert budget == pytest.approx(1.0 + 6.0 + run_bot.URGENT_HEADROOM_USD)


def test_call_budget_stop_is_recognized() -> None:
    envelope = ('agent failed (1): {"type":"result","subtype":"error_max_budget_usd",'
                '"is_error":true}')
    assert run_bot.is_call_budget_stop(RuntimeError(envelope))
    assert not run_bot.is_call_budget_stop(RuntimeError("agent failed (1): rate limited"))


class TestParallelResearchRuns:
    """--parallel-runs: the independent research runs share no state, so they may run
    concurrently. Same pool, same trace order, same cost — only wall clock changes."""

    ANGLES = config_with_tiers({"high": {"draws": 5, "searches": 5, "runs": 3,
                                        "min_sources": 0, "run_angles": ["F", "D", "A"],
                                        "supervisor": False}})

    class ConcurrentAgent:
        """Thread-safe scripted agent that records how many calls overlap."""

        def __init__(self, per_angle: dict[str, float]) -> None:
            self.per_angle = per_angle
            self.lock = __import__("threading").Lock()
            self.in_flight = 0
            self.max_in_flight = 0
            self.calls: list[dict[str, Any]] = []

        def __call__(self, cmd: str, prompt: str, system: str | None, timeout: int,
                     provider: str = "subscription",
                     strict_metering: bool = False) -> tuple[str, float, str]:
            with self.lock:
                self.in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.in_flight)
                self.calls.append({"cmd": cmd, "prompt": prompt, "system": system})
            try:
                time.sleep(0.05)
                letter = next((a for a in self.per_angle
                               if f"Angle {a} " in (system or "")), None)
                p = self.per_angle.get(letter, 0.5)
                return fenced({**RESEARCH, "probability": p}), 0.05, "claude-sonnet-5"
            finally:
                with self.lock:
                    self.in_flight -= 1

    def _run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
             parallel_runs: int) -> tuple[Any, dict[str, Any] | None]:
        agent = self.ConcurrentAgent({"F": 0.30, "D": 0.50, "A": 0.40})
        monkeypatch.setattr(run_bot, "run_agent", agent)
        args = argparse.Namespace(
            blind=False, effort="high", provider="subscription", timeout=60,
            dry_run=True, comment=False, budget=0.0, parallel_runs=parallel_runs,
            agent_cmd="claude -p --model claude-sonnet-5 --output-format json",
        )
        journal = Journal(str(tmp_path / f"j{parallel_runs}.jsonl"))
        spent = {"usd": 0.0}
        ok = run_bot.forecast_question(StubClient(), POST, QUESTION, args, self.ANGLES,
                                       journal, spent, None)
        assert ok
        rows = [json.loads(line) for line
                in (tmp_path / f"j{parallel_runs}.jsonl").read_text(
                    encoding="utf-8").splitlines()]
        agent.final_spent = spent["usd"]
        return agent, rows[-1]

    def test_runs_overlap_and_match_the_sequential_result(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        seq_agent, seq = self._run(monkeypatch, tmp_path, parallel_runs=1)
        par_agent, par = self._run(monkeypatch, tmp_path, parallel_runs=3)

        assert seq_agent.max_in_flight == 1  # default stays sequential
        assert par_agent.max_in_flight == 3  # the three research runs really overlap
        # identical work, identical answer and cost accounting
        assert len(par_agent.calls) == len(seq_agent.calls)
        assert par["probability"] == pytest.approx(seq["probability"])
        assert par["aggregation"] == seq["aggregation"]
        assert par_agent.final_spent == pytest.approx(seq_agent.final_spent)

    def test_trace_order_is_slot_order_not_finish_order(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        agent, record = self._run(monkeypatch, tmp_path, parallel_runs=3)
        trace = json.loads((Path(tmp_path) / record["trace_path"]).read_text(
            encoding="utf-8"))
        angles = [c.get("angle") for c in trace["calls"] if c.get("phase") == 1]
        assert angles == ["F", "D", "A"]

    def test_each_run_books_only_its_own_cost_when_runs_overlap(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # The ledger is shared between overlapping runs; a delta on it once booked the
        # sibling runs' calls to whichever run finished last ($1.88 for a $0.78 run).
        _, record = self._run(monkeypatch, tmp_path, parallel_runs=3)
        trace = json.loads((Path(tmp_path) / record["trace_path"]).read_text(
            encoding="utf-8"))
        assert [c["cost_usd"] for c in trace["calls"]] == [0.05, 0.05, 0.05]
        assert record["cost_usd"] == pytest.approx(0.15)


def test_billed_spend_waits_for_the_counter_to_settle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # OpenRouter's counter rises per request with lag: the first increase is partial.
    # 2026-09-22 the old poll recorded $0.3773 of a real $0.8418.
    reads = iter([10.0, 10.0, 10.38, 10.84, 10.84, 10.84])
    monkeypatch.setattr(run_bot, "openrouter_spend_usd", lambda timeout=20.0: next(reads))
    monkeypatch.setattr(run_bot.time, "sleep", lambda s: None)
    monkeypatch.setattr(run_bot, "MetaculusClient", lambda: ListClient([_open_post(1)]))
    monkeypatch.setattr(run_bot, "forecast_question",
                        lambda *a, **k: True)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    run_bot.main(["--tournament", "t", "--dry-run", "--provider", "openrouter",
                  "--budget", "5", "--journal", str(tmp_path / "j.jsonl")])
    rows = [json.loads(line) for line in
            (tmp_path / "provider_spend.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["billed_usd"] == pytest.approx(0.84)


class TestEffortLabel:
    """The journal's effort label is just the --effort tier name."""

    TIERS = {"low": {"draws": 1, "searches": 1, "runs": 1},
             "medium": {"draws": 5, "searches": 5, "runs": 3}}

    def test_given_low_keeps_low(self, monkeypatch: pytest.MonkeyPatch,
                                 tmp_path: Path) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [fenced(RESEARCH)],
                                config=config_with_tiers(self.TIERS), effort="low")
        assert ok and record is not None
        assert len(agent.calls) == 1
        assert record["effort"] == "low"

    def test_effort_flag_takes_only_the_three_tiers_and_defaults_to_medium(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for bad in (["--effort", "auto"], ["--min-effort", "medium"]):
            with pytest.raises(SystemExit) as exc:
                run_bot.main(["--tournament", "t", "--dry-run", *bad])
            assert exc.value.code == 2
        parsed: list[argparse.Namespace] = []
        real_parse = argparse.ArgumentParser.parse_args

        def capture(self: argparse.ArgumentParser, *a: Any, **k: Any) -> argparse.Namespace:
            parsed.append(real_parse(self, *a, **k))
            raise SystemExit(0)

        monkeypatch.setattr(argparse.ArgumentParser, "parse_args", capture)
        with pytest.raises(SystemExit):
            run_bot.main(["--tournament", "t", "--dry-run"])
        assert parsed[0].effort == "medium"


class TestMidTickArrivals:
    def test_newcomer_that_outranks_the_queue_ends_the_tick(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(run_bot, "MIDTICK_POLL_S", 0.0)
        monkeypatch.setattr(run_bot, "newly_opened_close_keys",
                            lambda *a, **k: ["0000-01-01"])
        code, forecasted = run_main(monkeypatch, tmp_path,
                                    [_open_post(i) for i in range(1, 4)])
        assert code == 0 and len(forecasted) == 1

    def test_no_newcomer_runs_the_whole_queue(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(run_bot, "MIDTICK_POLL_S", 0.0)
        monkeypatch.setattr(run_bot, "newly_opened_close_keys", lambda *a, **k: [])
        code, forecasted = run_main(monkeypatch, tmp_path,
                                    [_open_post(i) for i in range(1, 4)])
        assert code == 0 and len(forecasted) == 3
