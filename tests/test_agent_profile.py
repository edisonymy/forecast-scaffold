"""The agent command: model and effort in one place, the candidate slot, research tools."""

import json
import shlex
from pathlib import Path

from bot import run_bot


def test_agent_command_always_names_model_and_effort():
    tokens = shlex.split(run_bot.agent_command())
    assert tokens[tokens.index("--model") + 1] == run_bot.AGENT_MODEL
    assert tokens[tokens.index("--effort") + 1] == run_bot.AGENT_EFFORT
    assert "--output-format" in tokens and "--allowed-tools" in tokens
    custom = shlex.split(run_bot.agent_command("some-model", "max"))
    assert custom[custom.index("--model") + 1] == "some-model"
    assert custom[custom.index("--effort") + 1] == "max"
    injected = shlex.split(run_bot.agent_command("m --dangerous-flag", "high"))
    assert injected[injected.index("--model") + 1] == "m --dangerous-flag"  # one token


def test_with_candidate_swaps_the_model_and_optionally_the_effort():
    base = run_bot.agent_command("incumbent", "high")
    same_effort = shlex.split(run_bot.with_candidate(base, "candidate"))
    assert same_effort[same_effort.index("--model") + 1] == "candidate"
    assert same_effort[same_effort.index("--effort") + 1] == "high"
    own_effort = shlex.split(run_bot.with_candidate(base, "candidate@xhigh"))
    assert own_effort[own_effort.index("--model") + 1] == "candidate"
    assert own_effort[own_effort.index("--effort") + 1] == "xhigh"
    assert own_effort.count("--effort") == 1
    bare = shlex.split(run_bot.with_candidate("claude -p --model a", "b@low"))
    assert bare[-2:] == ["--effort", "low"]


def test_with_research_tools_writes_a_config_the_agent_cannot_loosen(tmp_path: Path):
    log = tmp_path / "calls.jsonl"
    cmd = shlex.split(run_bot.with_research_tools(
        run_bot.agent_command(), "metaculus.com,polymarket.com", log))
    allowed = cmd[cmd.index("--allowed-tools") + 1].split(",")
    assert {"WebSearch", "mcp__research__fetch_raw"} <= set(allowed)
    assert "--strict-mcp-config" in cmd
    config = json.loads(Path(cmd[cmd.index("--mcp-config") + 1]).read_text(encoding="utf-8"))
    args = config["mcpServers"]["research"]["args"]
    assert args[0].endswith("research_tools.py") and Path(args[0]).is_file()
    assert (tmp_path / "page_reader.py").is_file()
    assert (tmp_path / "browse.py").is_file()
    assert (tmp_path / "feeds.tsv").read_bytes() == (run_bot.ROOT / "bot/feeds.tsv").read_bytes()
    assert args[args.index("--deny-domains") + 1] == "metaculus.com,polymarket.com"
    assert args[args.index("--log") + 1] == str(log)


def test_take_tool_calls_counts_by_outcome_and_clears(tmp_path: Path):
    log = tmp_path / "calls.jsonl"
    assert run_bot.take_tool_calls(None) == {}  # no tools attached: nothing to say
    assert run_bot.take_tool_calls(log) == {"fetch_raw": 0}
    log.write_text("\n".join([
        json.dumps({"tool": "fetch_raw", "ok": True, "chars": 10, "host": "a.org"}),
        json.dumps({"tool": "fetch_raw", "ok": False, "chars": 0, "host": "b.org"}),
        "not json",
        json.dumps({"tool": "fetch_raw", "ok": True, "chars": 7, "host": "c.org"}),
    ]) + "\n", encoding="utf-8")
    assert run_bot.take_tool_calls(log) == {
        "fetch_raw": 2, "fetch_raw_failed": 1}
    assert run_bot.take_tool_calls(log) == {"fetch_raw": 0}  # cleared


def test_second_reader_results_do_not_double_count_pages(tmp_path: Path):
    log = tmp_path / "tools"
    log.write_text("\n".join(json.dumps({"tool": "fetch_raw", "ok": ok, "reader": reader})
                             for ok, reader in [(True, "sharp"), (False, "sharp_failed"),
                                                (True, "pdf"), (True, "untrusted")]))
    assert run_bot.take_tool_calls(log) == {
        "fetch_raw": 3, "fetch_raw_failed": 1, "fetch_raw_sharp": 1,
        "fetch_raw_sharp_failed": 1, "fetch_raw_pdf": 1,
    }


def test_requested_controls_and_confirmed_files_are_distinct(tmp_path: Path):
    log = tmp_path / "tools"
    log.write_text("\n".join(json.dumps({"tool": "fetch_raw", "ok": True, **fields})
                             for fields in [{"reader": "browser"}, {"render_requested": True},
                                            {"clicks_requested": True, "download_requested": True},
                                            {"download_requested": True, "download": "saved"},
                                            {"download": "saved", "render_requested": "no"}]))
    assert run_bot.take_tool_calls(log) == {
        "fetch_raw": 5, "fetch_raw_browser": 1, "fetch_raw_render_requested": 1,
        "fetch_raw_clicks_requested": 1, "fetch_raw_download_requested": 2, "fetch_raw_saved": 1,
    }


def test_blind_runs_carry_the_forecasting_sites_into_the_tool_deny_list():
    import re
    domains = re.findall(r"domain:([^)]+)", run_bot.ALWAYS_DISALLOWED + ","
                         + run_bot.BLIND_DISALLOWED)
    assert {"metaculus.com", "polymarket.com", "manifold.markets", "kalshi.com",
            "predictit.org"} <= set(domains)
    assert re.findall(r"domain:([^)]+)", run_bot.ALWAYS_DISALLOWED) == []


def test_fetch_outcomes_are_safe_subsets_of_legacy_totals(tmp_path: Path):
    log = tmp_path / "tools"
    log.write_text("\n".join(json.dumps({"tool": "fetch_raw", "ok": ok, "result": result})
                             for ok, result in [(True, "text"), (True, "no_match"),
                                                (True, "empty"), (True, "untrusted"),
                                                (False, "http_404"), (False, "text")]),
                   encoding="utf-8")
    assert run_bot.take_tool_calls(log) == {
        "fetch_raw": 4, "fetch_raw_text": 1, "fetch_raw_empty": 1, "fetch_raw_no_match": 1,
        "fetch_raw_failed": 2, "fetch_raw_http_404": 1,
    }
