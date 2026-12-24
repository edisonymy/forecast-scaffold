"""The research-source floor (v0.4.5): every research run must return at least
``tiers.*.min_sources`` distinct actually-consulted sources, announced in its system
prompt and enforced in the validate/repair loop BEFORE any forecast is accepted.

Provenance: the first live tournament batch put its most crowd-divergent calls on its
thinnest research — the MC/numeric single-run paths had no dossier contract, and q44381
recorded a confident forecast with zero sources.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bot"))

import run_bot  # noqa: E402

from forecast_scaffold.core import DEFAULTS, Journal  # noqa: E402

POST = {"id": 1, "title": "Will X happen?"}
BINARY_Q = {
    "id": 1,
    "type": "binary",
    "title": "Will X happen?",
    "resolution_criteria": "Resolves YES per source S.",
    "scheduled_close_time": "2026-12-01T00:00:00Z",
    "scheduled_resolve_time": "2026-12-15T00:00:00Z",
}
MC_Q = {
    "id": 2,
    "type": "multiple_choice",
    "title": "Which of A/B?",
    "options": ["A", "B"],
    "resolution_criteria": "Resolves to the winner.",
    "scheduled_close_time": "2026-12-01T00:00:00Z",
    "scheduled_resolve_time": "2026-12-15T00:00:00Z",
}


def fenced(payload: dict[str, Any]) -> str:
    return f"```json\n{json.dumps(payload)}\n```"


class ScriptedAgent:
    """Replaces run_bot.run_agent; returns scripted outputs and records every call."""

    def __init__(self, outputs: list[str]) -> None:
        self.outputs = list(outputs)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, cmd: str, prompt: str, system: str | None, timeout: int,
                 provider: str = "subscription") -> tuple[str, float, str]:
        self.calls.append({"cmd": cmd, "prompt": prompt, "system": system})
        if not self.outputs:
            raise RuntimeError("script exhausted")
        return self.outputs.pop(0), 0.05, "claude-sonnet-5"


class StubClient:
    def community_prediction(self, question: dict[str, Any]) -> float:
        return 0.5


def tiers(min_sources: int, runs: int = 1) -> dict[str, Any]:
    merged = json.loads(json.dumps(DEFAULTS))
    merged["tiers"] = {"medium": {
        "draws": 5, "searches": 5, "runs": runs, "run_models": [],
        "min_sources": min_sources, "run_angles": ["P"] * runs,
    }}
    return merged


def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outputs: list[str],
        config: dict[str, Any], question: dict[str, Any],
        ) -> tuple[ScriptedAgent, dict[str, Any] | None, bool]:
    agent = ScriptedAgent(outputs)
    monkeypatch.setattr(run_bot, "run_agent", agent)
    args = argparse.Namespace(
        blind=False, effort="medium", provider="subscription", timeout=60,
        dry_run=True, comment=False, budget=0.0,
        agent_cmd=("claude -p --model claude-sonnet-5 --output-format json "
                   "--allowed-tools Read,Glob,Grep,WebSearch,WebFetch"),
    )
    journal_path = tmp_path / "j.jsonl"
    ok = run_bot.forecast_question(
        StubClient(), POST, question, args, config, Journal(str(journal_path)),
        {"usd": 0.0}, None,
    )
    record = None
    if journal_path.exists() and journal_path.read_text(encoding="utf-8").strip():
        record = json.loads(journal_path.read_text(encoding="utf-8").splitlines()[-1])
    return agent, record, ok


THIN_MC = {"probabilities": {"A": 0.6, "B": 0.4}, "reasoning": "from memory", "sources": []}
# reference_class is now a research-run requirement for MC (v0.4.6), so the "researched"
# fixture that stands in for a valid repaired payload carries one.
RESEARCHED_MC = {"probabilities": {"A": 0.6, "B": 0.4}, "reasoning": "researched",
                 "reference_class": "past comparable cases", "base_rate": {"A": 0.55, "B": 0.45},
                 "sources": ["https://s/1", "https://s/2", "https://s/3"]}

NUMERIC_Q = {
    "id": 3,
    "type": "numeric",
    "title": "How many filings?",
    "scaling": {"range_min": 0, "range_max": 100},
    "resolution_criteria": "Resolves to the count.",
    "scheduled_close_time": "2026-12-01T00:00:00Z",
    "scheduled_resolve_time": "2026-12-15T00:00:00Z",
}
RESEARCHED_NUMERIC = {
    "percentiles": {"10": 10, "25": 20, "50": 30, "75": 40, "90": 50},
    "reasoning": "researched", "reference_class": "past quarters", "base_rate": 30,
    # v0.4.26 dispersion contract: research runs on continuous types must state the
    # analysis-implied 10-90 width and its basis; declared 40 >= 0.75*45 passes the check.
    "dispersion_90_10": 45, "dispersion_basis": "SD of quarterly changes 17.6 x 2.56",
    "sources": ["https://s/1", "https://s/2", "https://s/3"],
}


class TestDistinctSourceCount:
    def test_dedupes_after_trimming(self) -> None:
        assert run_bot.distinct_source_count(
            {"sources": ["https://a", "https://a ", "https://a"]}) == 1

    def test_ignores_blank_and_nonlist(self) -> None:
        assert run_bot.distinct_source_count({"sources": ["", "  ", "https://a"]}) == 1
        assert run_bot.distinct_source_count({"sources": "https://a"}) == 0
        assert run_bot.distinct_source_count({}) == 0


class TestFloorOnResearchRun:
    def test_thin_mc_run_gets_repair_retry_then_records(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        # The observed q44381 failure class: an MC forecast straight from memory.
        agent, record, ok = run(monkeypatch, tmp_path,
                                [fenced(THIN_MC), fenced(RESEARCHED_MC)],
                                tiers(min_sources=3), MC_Q)
        assert ok and record is not None
        assert record["research"]["n_searches"] == 3
        retry = agent.calls[1]["prompt"]
        assert "0 distinct source(s)" in retry and "at least 3" in retry

    def test_duplicates_count_once(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        padded = dict(THIN_MC, sources=["https://a", "https://a", "https://a"])
        agent, record, ok = run(monkeypatch, tmp_path,
                                [fenced(padded), fenced(RESEARCHED_MC)],
                                tiers(min_sources=3), MC_Q)
        assert ok and record is not None
        assert len(agent.calls) == 2 and "listed 1 distinct" in agent.calls[1]["prompt"]

    @pytest.mark.parametrize("second", [
        fenced({**THIN_MC, "probabilities": {"A": 0.7, "B": 0.3}}),  # thin again
        "no json at all",                                            # unusable
        None,                                                        # the call dies
    ])
    def test_a_thin_answer_is_used_when_the_second_try_is_no_better(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, second: str | None) -> None:
        # q46188 had three complete forecasts thrown away for listing no sources (2026-10-10,
        # a provider with no working search) and closed with none.
        agent, record, ok = run(monkeypatch, tmp_path,
                                [fenced(THIN_MC), *([second] if second else [])],
                                tiers(min_sources=3), MC_Q)
        assert len(agent.calls) == 2  # asked once, never more
        assert ok and record is not None
        assert record["probabilities"][0] == (0.7 if second and "0.7" in second else 0.6)
        assert not (tmp_path / "failures.jsonl").exists()

    def test_an_unusable_answer_is_still_refused(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        bad = fenced({**RESEARCHED_MC, "probabilities": {"A": 0.6, "C": 0.4}})
        _, record, ok = run(monkeypatch, tmp_path, [bad, bad], tiers(min_sources=3), MC_Q)
        assert not ok and record is None
        assert (tmp_path / "failures.jsonl").exists()

    def test_floor_announced_in_research_system_prompt(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        agent, _, ok = run(monkeypatch, tmp_path, [fenced(RESEARCHED_MC)],
                           tiers(min_sources=3), MC_Q)
        assert ok
        assert "at least 3 DISTINCT" in agent.calls[0]["system"]

    def test_floor_zero_disables_announcement_and_check(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        agent, _, ok = run(monkeypatch, tmp_path, [fenced(THIN_MC)],
                           tiers(min_sources=0), MC_Q)
        assert ok and len(agent.calls) == 1
        assert "## Sources" not in agent.calls[0]["system"]


class TestRepairedOnRetryMarker:
    """A payload accepted on attempt 2 must leave a trace: today it is otherwise
    indistinguishable from a clean first attempt (``errors`` resets to [] on success and
    nothing is printed or journaled). The one_run loop knows ``attempt`` — this is the
    natural point to say so."""

    def test_marker_prints_when_accepted_on_retry(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
            capsys: pytest.CaptureFixture[str]) -> None:
        agent, record, ok = run(monkeypatch, tmp_path,
                                [fenced(THIN_MC), fenced(RESEARCHED_MC)],
                                tiers(min_sources=3), MC_Q)
        assert ok and record is not None
        out = capsys.readouterr().out
        assert f"repaired on retry: {MC_Q['id']}" in out
        # names what was repaired: the source-floor rejection that forced the retry.
        assert "0 distinct source(s)" in out

    def test_no_marker_on_clean_first_attempt(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
            capsys: pytest.CaptureFixture[str]) -> None:
        agent, record, ok = run(monkeypatch, tmp_path, [fenced(RESEARCHED_MC)],
                                tiers(min_sources=3), MC_Q)
        assert ok and record is not None and len(agent.calls) == 1
        out = capsys.readouterr().out
        assert "repaired on retry" not in out


class TestReferenceClassAdvice:
    """MC and continuous research runs are asked for a reference_class (the even-spread
    32/31/34 miss never derived a prior from one). Asked, not policed: leaving it out costs
    neither the answer nor a second call."""

    @pytest.mark.parametrize("question, full", [
        (MC_Q, RESEARCHED_MC), (NUMERIC_Q, RESEARCHED_NUMERIC)])
    def test_leaving_the_supporting_fields_out_costs_nothing(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
            question: dict[str, Any], full: dict[str, Any]) -> None:
        bare = {k: v for k, v in full.items() if k not in (
            "reference_class", "base_rate", "dispersion_90_10", "dispersion_basis")}
        agent, record, ok = run(monkeypatch, tmp_path, [fenced(bare)],
                                tiers(min_sources=3), question)
        assert ok and record is not None and len(agent.calls) == 1

    def test_min_sources_zero_does_not_require_reference_class(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        # A reasoning-tier run (min_sources=0) never has to name a reference class.
        no_ref = {"probabilities": {"A": 0.6, "B": 0.4}, "reasoning": "from memory",
                  "sources": []}
        agent, record, ok = run(monkeypatch, tmp_path, [fenced(no_ref)],
                                tiers(min_sources=0), MC_Q)
        assert ok and record is not None and len(agent.calls) == 1
        assert "Reference-class floor" not in agent.calls[0]["system"]

    def test_mc_base_rate_not_summing_to_one_accepted(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        # base_rate is an anchor, not the submission: valid labels but summing to 1.2 is fine.
        payload = {"probabilities": {"A": 0.6, "B": 0.4}, "reasoning": "researched",
                   "reference_class": "past cases", "base_rate": {"A": 0.6, "B": 0.6},
                   "sources": ["https://s/1", "https://s/2", "https://s/3"]}
        agent, record, ok = run(monkeypatch, tmp_path, [fenced(payload)],
                                tiers(min_sources=3), MC_Q)
        assert ok and record is not None and len(agent.calls) == 1

    def test_binary_research_run_needs_no_reference_class(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        no_ref = {"probability": 0.6, "reasoning": "researched",
                  "sources": ["https://s/1", "https://s/2", "https://s/3"]}
        agent, record, ok = run(monkeypatch, tmp_path, [fenced(no_ref)],
                                tiers(min_sources=3), BINARY_Q)
        assert ok and record is not None and len(agent.calls) == 1
        assert "Reference-class floor" not in agent.calls[0]["system"]

    def test_reference_class_announced_for_mc_research(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        agent, _, ok = run(monkeypatch, tmp_path, [fenced(RESEARCHED_MC)],
                           tiers(min_sources=3), MC_Q)
        assert ok
        assert "## Reference class" in agent.calls[0]["system"]


class TestResearchChecklist:
    """v0.4.24: the record-only checklist ships in the research run's guidance and in the
    skill's references/research.md. The reasoning TIPS drafted beside it failed their
    preregistered A/B and must never appear in a prompt; what makes these items shippable is
    precisely that they are record-only — so the direction ban is a test, not a convention.

    DELIBERATE SURFACE DIVERGENCE (post-ship red team, 2026-08-09): the market-metadata item
    appears ONLY in the skill reference. The bot constant reaches blind runs and the
    market-blind angle F, where "record the market price" would contradict BLIND_SECTION;
    sighted bot runs get the recording detail inside ``crowd_signals`` (which carries the
    contract-match guardrail). Tests below pin both the shared sentences and the divergence."""

    # Whitespace-normalized, `**` stripped: the bot prompt wraps at ~95 chars with no bold,
    # research.md wraps at ~98 with bold lead-ins, and the SENTENCES must still be identical.
    ITEMS = (
        'Deciding-body calendar: term dates, recesses, scheduled sessions, bulletin cadence. '
        'Record a found schedule as a fact; record a not-found schedule as "searched, absent" '
        "— nothing more.",
        "Trend questions: current level, current rate, the rate's own trajectory, one named "
        "regime-break candidate in each direction, and whether simple continuation exits the "
        "range by the deadline.",
        "Named resolution source: when it next updates relative to the deadline.",
        # [ADDED 2026-09-03] the two measured-width items: the empirical h-step spread of a
        # series, and the empirical frequency of an event in same-length windows. Record-only
        # like the rest — the fact is written down; the number is the forecaster's.
        "Series questions (a level, price, index, count or poll with a history): the observed "
        "spread of past changes over windows the same length as the remaining horizon — its "
        "10th-90th range over the last one to two years, naming the series and the window.",
        "Event-in-window questions (will X happen between two dates): out of the same-length "
        "windows in the last one to two years, how many contained an X — the count, the "
        "windows checked, and the source.",
    )
    MARKET_ITEM_SKILL = (
        "Any relevant market: price, venue, liquidity/volume, timestamp of the last meaningful "
        "move — after checking the contract actually matches the question's resolution terms "
        "(threshold, deadline, source, fine print); a near-miss contract is evidence, not an "
        "anchor."
    )

    @staticmethod
    def flat(text: str) -> str:
        return " ".join(text.replace("**", "").split())

    def test_checklist_reaches_the_research_run(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        agent, _, ok = run(monkeypatch, tmp_path, [fenced(RESEARCHED_MC)],
                           tiers(min_sources=3), MC_Q)
        assert ok
        system = self.flat(agent.calls[0]["system"])
        assert "## Research checklist (record-only)" in system
        for item in self.ITEMS:
            assert item in system, item

    def test_every_research_run_carries_it(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        # Every run is an independent research run, so each gets the research guidance
        # and the floor announcement.
        research = {"probability": 0.30, "reasoning": "researched", "reference_class": "R",
                    "base_rate": 0.2,
                    "sources": ["https://s/1", "https://s/2", "https://s/3"]}
        agent, _, ok = run(monkeypatch, tmp_path, [fenced(research)] * 3,
                           tiers(min_sources=3, runs=3), BINARY_Q)
        assert ok
        assert len(agent.calls) == 3
        for call in agent.calls:
            assert "Research checklist" in call["system"]
            assert "## Sources" in call["system"]

    def test_skill_reference_carries_the_same_items(self) -> None:
        text = self.flat(
            (ROOT / "skills" / "forecast" / "references" / "research.md")
            .read_text(encoding="utf-8")
        )
        assert "## Record these facts" in text
        for item in self.ITEMS:
            assert item in text, item
        assert self.MARKET_ITEM_SKILL in text

    def test_market_item_stays_off_the_bot_constant_but_in_crowd_signals(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        # The bot checklist must stay blind-safe: no market instruction in the constant
        # (it reaches blind runs and angle F). Sighted runs get the recording detail via
        # crowd_signals in the BRIEF instead.
        from bot.run_bot import RESEARCH_CHECKLIST_SECTION
        assert "market" not in RESEARCH_CHECKLIST_SECTION.lower()
        research = {"probability": 0.30, "dossier": "- fact A (src, 2026)",
                    "reasoning": "researched", "reference_class": "R", "base_rate": 0.2,
                    "sources": ["https://s/1", "https://s/2", "https://s/3"]}
        agent, _, ok = run(monkeypatch, tmp_path, [fenced(research)],
                           tiers(min_sources=3), BINARY_Q)
        assert ok
        brief = self.flat(agent.calls[0]["prompt"])
        assert "Record the price, venue, liquidity/volume" in brief
        assert "dossier" not in brief  # independent runs write no dossier

    def test_no_probability_direction_on_either_surface(self) -> None:
        """Record-only means record-only: nothing here may tell the forecaster which way to
        move, in numbers or in prose (imperative caution text flattens LLM forecasts toward
        50 — arXiv 2506.01578, and the red team flagged directional variants of the
        not-found-schedule bullet specifically)."""
        banned = (
            "single digit", "floor", "ceiling", " cap", "at least", "at most", "no more than",
            "no lower", "no higher", "%", "probability", "likely", "unlikely", "odds",
            "increase", "decrease", "raise", "lower ", "shade", "should be", "treat as",
        )
        research_md = (ROOT / "skills" / "forecast" / "references" / "research.md").read_text(
            encoding="utf-8")
        start = research_md.index("## Record these facts")
        surfaces = {
            "bot": run_bot.RESEARCH_CHECKLIST_SECTION,
            "research.md": research_md[start:research_md.index("## Red-team")],
        }
        for name, surface in surfaces.items():
            lowered = surface.lower()
            for word in banned:
                assert word not in lowered, f"{name}: directional wording {word!r}"


class TestDefaults:
    def test_every_tier_ships_the_same_floor(self) -> None:
        # Uniform since the 2026-09-03 operator decision (was 1/3/5): a tier sets how much
        # independent judgment a question gets, never how carefully one run reads the world.
        for tier in ("low", "medium", "high"):
            assert DEFAULTS["tiers"][tier]["min_sources"] == 3
            assert DEFAULTS["tiers"][tier]["searches"] == 10

    def test_floor_never_exceeds_the_search_budget(self) -> None:
        for tier, params in DEFAULTS["tiers"].items():
            assert params["min_sources"] <= params["searches"], tier


class TestDispersionAdvice:
    """Runs on continuous types state dispersion_90_10 (the 10-90 width their own analysis
    implies) as a check on themselves. The harness used to reject percentiles narrower than
    0.75x of it; all three rejections in 366 runs were unit mix-ups (basis points against
    percent, q46014 and q47178), each paying for a second run that changed nothing."""

    @pytest.mark.parametrize("stated", [45, 4500, "wide", -3])
    def test_the_stated_width_never_blocks_an_answer(
            self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stated: Any) -> None:
        narrow = {**RESEARCHED_NUMERIC, "dispersion_90_10": stated,
                  "percentiles": {"10": 26, "25": 28, "50": 30, "75": 32, "90": 34}}
        agent, record, ok = run(monkeypatch, tmp_path, [fenced(narrow)],
                                tiers(min_sources=3), NUMERIC_Q)
        assert ok and record is not None and len(agent.calls) == 1
        assert record["percentiles"]["90"] == 34.0
        assert record.get("dispersion_90_10") == (None if stated == "wide" else stated)

    def test_contract_offers_the_dispersion_fields(self) -> None:
        assert "dispersion_90_10" in run_bot.CONTRACT
        assert "dispersion_basis" in run_bot.CONTRACT
