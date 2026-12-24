"""What a research run writes is untrusted: it must not stall, crash or switch off the bot."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bot"))

import run_bot  # noqa: E402


def block(payload: object) -> str:
    return f"```json\n{json.dumps(payload)}\n```"


def test_the_last_block_is_the_answer():
    first, last = block({"probability": 0.2}), block({"probability": 0.3})
    text = f"First {first} then {last} done. ```json {{"
    assert run_bot.extract_json(text) == {"probability": 0.3}


def test_a_reply_full_of_opening_fences_does_not_stall():
    start = time.monotonic()
    with pytest.raises(ValueError, match="no fenced json"):
        run_bot.extract_json("```json {" * 100_000)
    assert time.monotonic() - start < 5  # took hours


def test_an_answer_too_long_to_commit_is_sent_back():
    with pytest.raises(ValueError, match="characters long"):
        run_bot.extract_json(block({"probability": 0.2, "reference_class": "x" * 300_000}))


def test_half_an_emoji_does_not_lose_the_forecast(tmp_path):
    payload = run_bot.extract_json(block({"reasoning": "up \ud83d or \U0001f600"}))
    assert payload == {"reasoning": "up ? or \U0001f600"}
    run_bot.write_trace(tmp_path / "t.json", {"calls": [{"reasoning": "\ud83d"}]})
    assert json.loads((tmp_path / "t.json").read_text(encoding="utf-8"))["calls"]


@pytest.mark.parametrize("cost", ["NaN", "-5", "Infinity"])
def test_a_forged_cost_cannot_switch_the_budget_off(monkeypatch, cost):
    reply = f'{{"result": "x", "total_cost_usd": {cost}, "modelUsage": {{}}}}'
    monkeypatch.setattr(run_bot.subprocess, "run", lambda cmd, **_:
                        subprocess.CompletedProcess(cmd, 0, reply, ""))
    assert run_bot.run_agent("claude -p --model m", "Go.", None, 5)[1] == 0.0


def test_github_does_not_obey_what_the_bot_prints():
    for name, runs in (("bot.yml", 2), ("bot-test.yml", 1)):
        text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        lines = [line.strip() for line in text.splitlines()]
        starts = [i for i, line in enumerate(lines) if line.startswith("python bot/run_bot.py ")]
        assert len(starts) == runs
        assert all("::stop-commands::" in lines[i - 1] for i in starts)
