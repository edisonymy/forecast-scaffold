"""A research trace measures one whole slot, including its repair."""

import argparse
import json
from pathlib import Path

import pytest

from bot import run_bot


def run_slot(monkeypatch, log: Path, replies):
    state = run_bot.QuestionRun({"type": "binary"}, argparse.Namespace(provider="test"),
                                spent=None, deadline=None)
    parity = []
    monkeypatch.setattr(run_bot, "check_search_parity", lambda _, u: parity.append(u))
    scripted = iter(replies)

    def agent(*args):
        output, usage = next(scripted)
        if output is None:
            raise RuntimeError("agent failed (1)")
        if usage:
            run_bot._set_call_usage(usage)
        return output, 0.5, "test-model"

    monkeypatch.setattr(run_bot, "run_agent", agent)
    run_bot.research_run(state, "agent", "", "", 60, tools_log=log,
                         trace_meta={"stage": "angle_research"})
    return state.trace_calls[0], parity


GOOD = '```json\n{"probability": 0.4, "searches_used": 1e900}\n```'
BAD = '```json\n{"probability": 2}\n```'


def test_usage_across_repair_matches_whole_run_cost_and_tools(monkeypatch, tmp_path):
    log = tmp_path / "tools"
    log.write_text(json.dumps({"tool": "fetch_raw", "ok": True}) + "\n" +
                   json.dumps({"tool": "fetch_raw", "ok": False}), encoding="utf-8")
    call, parity = run_slot(monkeypatch, log, [
        (BAD, {"web_search": 5, "output": 11, "thinking": None, "cost_usd_envelope": 0.5}),
        (GOOD, {"web_search": 0, "output": 17, "thinking": None, "cost_usd_envelope": 0.5}),
    ])
    assert call["ok"] and call["estimate"] == 0.4 and "searches_used" not in call
    assert call["validation_errors_first_attempt"]
    assert call["attempts"] == call["usage_envelopes"] == 2
    usage = call["usage"]
    assert usage["cost_usd_envelope"] == call["cost_usd"] == 1
    assert usage["output"] == 28 and usage["thinking"] is None
    assert usage["web_search"] == 5 and parity == [usage]
    assert usage["fetch_raw"] == usage["fetch_raw_failed"] == 1
    assert not log.read_text(encoding="utf-8")


@pytest.mark.parametrize("replies,ok", [
    ([(BAD, {"output": 7}), (None, {})], False),
    ([(None, {}), (GOOD, {"output": 7})], True),
    ([("broken JSON", {"output": 7}), (GOOD, {})], True),
])
def test_missing_envelope_never_duplicates_the_last_one(monkeypatch, tmp_path, replies, ok):
    run_bot._set_call_usage({"output": 999})
    call, parity = run_slot(monkeypatch, tmp_path / "log", replies)
    assert call["ok"] is ok and not parity
    assert (call["attempts"], call["usage_envelopes"]) == (2, 1)
    assert call["usage"]["output"] == 7


def test_tools_independent_of_envelope_and_unreadable_log(monkeypatch, tmp_path):
    log = tmp_path / "tools"
    log.write_text('{"tool": "fetch_raw", "ok": true}', encoding="utf-8")
    call, parity = run_slot(monkeypatch, log, [(GOOD, {})])
    assert call["ok"] and not parity and call["usage_envelopes"] == 0
    assert call["usage"]["fetch_raw"] == 1 and "web_search" not in call["usage"]
    # A directory in place of the optional log must not lose a valid answer.
    call, parity = run_slot(monkeypatch, tmp_path, [(GOOD, {"web_search": 0})])
    assert call["ok"] and call["usage"] == {"web_search": 0} and parity == [call["usage"]]


def test_missing_repair_count_is_not_a_complete_total(monkeypatch, tmp_path):
    call, _ = run_slot(monkeypatch, tmp_path / "log", [
        (BAD, {"web_search": 5}), (GOOD, {"output": 7})])
    assert call["usage"]["web_search"] == 5
    assert run_bot.research_digest({"sources": ["a"]}, [call])["n_searches"] is None


def test_explicit_zero_searches_survives_without_a_server_tool_block():
    summary = run_bot._usage_summary
    assert summary({})["web_search"] is None
    assert summary({"modelUsage": {"model": {"webSearchRequests": 0}}})["web_search"] == 0
    assert summary({"modelUsage": {"model": {"webSearchRequests": "3"}}})["web_search"] == 3
