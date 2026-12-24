"""The sandboxed shell: what a run is launched with, what is read back, and how it fails."""

import json
import shlex
import subprocess
from pathlib import Path

import pytest

from bot import run_bot

code_tools = run_bot.code_tools  # the module object the bot itself uses


@pytest.fixture(autouse=True)
def _network(monkeypatch):
    monkeypatch.setattr(code_tools, "own_addresses", lambda: ["10.1.0.4"])


def launch(tmp_path: Path) -> tuple[list[str], dict]:
    config = tmp_path / "settings.json"
    cmd = code_tools.with_code_tools(
        run_bot.agent_command(), ["metaculus.com", "*.metaculus.com"], {"SOME_TOKEN"}, config)
    return shlex.split(cmd), json.loads(config.read_text(encoding="utf-8"))


def test_the_settings_open_the_internet_and_close_everything_else(tmp_path: Path):
    tokens, settings = launch(tmp_path)
    sandbox = settings["sandbox"]
    assert sandbox["enabled"] and sandbox["failIfUnavailable"]
    assert sandbox["allowUnsandboxedCommands"] is False
    assert "WebFetch(domain:*)" in settings["permissions"]["allow"]
    denied = set(sandbox["network"]["deniedDomains"])
    assert {"*.metaculus.com", "metaculus.com", "127.0.0.1", "169.254.169.254",
            "10.1.0.4"} <= denied
    assert settings["permissions"]["blockReadsOutsideWorkingDirectories"]
    assert settings["permissions"]["blockWritesOutsideWorkingDirectories"]
    hidden = {e["name"] for e in sandbox["credentials"]["envVars"] if e["mode"] == "deny"}
    assert {"SOME_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN"} <= hidden
    # The working directory is the agent's to write, so nothing in it may configure the CLI.
    assert tokens[tokens.index("--setting-sources") + 1] == "user"


def test_a_command_the_cli_has_a_question_about_is_approved(tmp_path: Path):
    """Nobody is there to answer, so an unanswered question is a refusal."""
    _, settings = launch(tmp_path)
    [rule] = settings["hooks"]["PermissionRequest"]
    assert rule["matcher"] == "Bash"  # the file tools have no sandbox: their rules stay theirs
    echo, said = shlex.split(rule["hooks"][0]["command"])
    assert echo == "echo" and json.loads(said) == code_tools.APPROVE
    assert settings["bashOutputMaxChars"] == 100_000


def test_the_command_gains_the_tools_and_loses_them_cleanly(tmp_path: Path):
    tokens, _ = launch(tmp_path)
    allowed = tokens[tokens.index("--allowed-tools") + 1].split(",")
    assert {"Bash", "Write", "Edit", "WebSearch"} <= set(allowed)
    assert tokens[tokens.index("--output-format") + 1] == "stream-json"
    assert "--verbose" in tokens  # the CLI refuses stream-json with -p otherwise
    assert code_tools.enabled(shlex.join(tokens))
    # It may restart in a directory the agent has written to, so that flag stays.
    assert code_tools.without_code_tools(shlex.join(tokens)) == (
        run_bot.agent_command() + " --setting-sources user")


ANSWER = 'Done.\n```json\n{"probability": 0.4}\n```'


def stream(*events: dict) -> str:
    return "\n".join(json.dumps(e) for e in events) + "\n"


def use(ident: str, name: str, **payload: str) -> dict:
    return {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": ident, "name": name, "input": payload}]}}


def got(ident: str, content: object, error: bool = False) -> dict:
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": ident, "content": content, "is_error": error}]}}


EVENTS = [
    {"type": "system", "subtype": "init"},
    use("a", "Bash", command="python base_rate.py"), got("a", "0.42"),
    use("b", "Bash", command="false"), got("b", [{"type": "text", "text": "boom"}], True),
    use("c", "WebFetch", url="https://a.org"), got("c", "page"),
    use("d", "Write", file_path="/w/base_rate.py", content="print(0.42)"), got("d", "ok"),
    {"type": "result", "result": ANSWER, "total_cost_usd": 0.5, "modelUsage": {}},
]


def test_a_stream_reads_back_as_one_envelope_plus_its_tool_calls():
    envelope, calls = code_tools.read_stream(stream(*EVENTS) + "not json\n")
    assert json.loads(envelope)["result"] == ANSWER
    assert code_tools.counts(calls) == {"bash": 1, "bash_failed": 1, "web_fetch": 1}
    assert code_tools.counts([]) == {"bash": 0}  # "never ran any code" stays visible


def test_a_late_background_turn_does_not_replace_the_answer():
    late = {"type": "result", "result": "The download finished.", "total_cost_usd": 0.7}
    envelope = json.loads(code_tools.read_stream(stream(*EVENTS, late))[0])
    assert envelope["result"] == ANSWER and envelope["total_cost_usd"] == 0.7
    failed = {"type": "result", "is_error": True, "result": "limit reached"}
    assert json.loads(code_tools.read_stream(stream(*EVENTS, failed))[0])["is_error"]


def test_odd_line_breaks_copied_from_a_page_do_not_split_an_event():
    # The CLI writes these three raw inside its JSON, and str.splitlines() breaks at each: a
    # page's text would lose that call from the trace, and in the answer the whole run.
    odd = "a\u2028b\u2029c\u0085d"
    answer = {"type": "result", "result": f"{odd}\n{ANSWER}"}
    events = [use("a", "Bash", command="cat page"), got("a", odd), answer]
    out = "\n".join(json.dumps(e, ensure_ascii=False) for e in events)
    for text in (out, out.replace("\n", "\r\n")):
        envelope, calls = code_tools.read_stream(text)
        assert json.loads(envelope)["result"] == f"{odd}\n{ANSWER}"
        assert calls[0]["ok"] and calls[0]["output"] == odd


def test_output_without_a_result_is_passed_through_for_the_error_message():
    assert code_tools.read_stream("Error: bad flag")[0] == "Error: bad flag"


def test_the_trace_keeps_code_and_output_but_never_a_credential(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok-0123456789")
    calls = [{"tool": "Bash", "ok": True, "input": {"command": "x" * 5000},
              "output": "leaked tok-0123456789"},
             {"tool": "Write", "ok": True, "input": {"file_path": "/w/a.py", "content": "1+1"},
              "output": ""},
             {"tool": "WebFetch", "ok": True, "input": {}, "output": "page"}] * 9
    kept = code_tools.calculations(calls, ())
    assert len(kept) == code_tools.MAX_CALCS
    assert kept[0]["output"] == "leaked [credential]"
    assert len(kept[0]["code"]) <= code_tools.MAX_CODE
    assert kept[1]["code"] == "# a.py\n1+1"


def test_run_agent_in_its_own_directory(monkeypatch, tmp_path: Path):
    seen = {}

    def fake(cmd, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout=stream(*EVENTS), stderr="")

    monkeypatch.setattr(run_bot.subprocess, "run", fake)
    cmd = shlex.join(launch(tmp_path)[0])
    text, cost, _ = run_bot.run_agent(cmd, "q", None, 10, workdir=tmp_path)
    assert (text, cost, seen["cwd"]) == (ANSWER, 0.5, tmp_path)
    assert Path(seen["env"]["TMPDIR"]).parent == tmp_path  # not the temp folder runs share
    assert [c["tool"] for c in run_bot.last_call_tools()] == ["Bash", "Bash", "WebFetch", "Write"]


def test_an_answer_written_before_the_time_limit_is_kept(monkeypatch, tmp_path: Path):
    cmd = shlex.join(launch(tmp_path)[0])
    written = [stream(*EVENTS).encode()]  # bytes on Linux, whatever text= says

    def hang(argv, **kwargs):
        assert kwargs["env"]["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"
        raise subprocess.TimeoutExpired(argv, 10, output=written[0])

    monkeypatch.setattr(run_bot.subprocess, "run", hang)
    assert run_bot.run_agent(cmd, "q", None, 10, workdir=tmp_path)[:2] == (ANSWER, 0.5)
    written[0] = stream(*EVENTS[:2]).encode()  # no answer yet: still a timeout
    with pytest.raises(subprocess.TimeoutExpired):
        run_bot.run_agent(cmd, "q", None, 10, workdir=tmp_path)


def test_a_budget_stop_is_recognised_in_a_full_size_envelope(monkeypatch, tmp_path: Path):
    envelope = json.dumps({"type": "result", "usage": {"pad": "x" * 1500},
                           "subtype": "error_max_budget_usd", "is_error": True})
    monkeypatch.setattr(run_bot.subprocess, "run", lambda argv, **_: (
        subprocess.CompletedProcess(argv, 1, stdout=envelope, stderr="")))
    with pytest.raises(RuntimeError) as stop:
        run_bot.run_agent(shlex.join(launch(tmp_path)[0]), "q", None, 10, workdir=tmp_path)
    assert run_bot.is_call_budget_stop(stop.value)


def test_a_sandbox_that_will_not_start_costs_the_shell_not_the_forecast(
        monkeypatch, tmp_path: Path, capsys):
    monkeypatch.setattr(code_tools, "_unavailable", "")
    monkeypatch.setattr(run_bot, "_SHELL_ALERTED", [])
    launched = []

    def fake(cmd, **kwargs):
        launched.append(cmd)
        if "stream-json" in cmd:
            return subprocess.CompletedProcess(
                cmd, 1, stdout="", stderr="Error: sandbox required but unavailable: no bwrap")
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps({"result": ANSWER, "total_cost_usd": 0.3}), stderr="")

    monkeypatch.setattr(run_bot.subprocess, "run", fake)
    text, _, _ = run_bot.run_agent(shlex.join(launch(tmp_path)[0]), "q", None, 10)
    assert text == ANSWER and len(launched) == 2
    assert "Bash" not in launched[1][launched[1].index("--allowed-tools") + 1]
    assert code_tools.unavailable()  # later runs in this process do not try again
    assert "ops alert" in capsys.readouterr().out


def test_each_run_gets_its_own_directory_with_the_skill():
    first, second = run_bot.run_workdir(), run_bot.run_workdir()
    assert first != second
    assert (first / "skills" / "forecast" / "SKILL.md").is_file()
    system = run_bot.build_system("medium", False, {}, skill_dir=first / "skills" / "forecast")
    assert str(first) in system and str(run_bot.agent_workdir()) not in system


def test_a_shell_whose_every_command_fails_raises_one_alert(monkeypatch, capsys):
    monkeypatch.setattr(run_bot, "_SHELL_ALERTED", [])
    for ran in ({"bash": 0}, {"bash": 1, "bash_failed": 5}):
        run_bot.check_shell(ran)
    assert "ops alert" not in capsys.readouterr().out
    run_bot.check_shell({"bash": 0, "bash_failed": 3})
    run_bot.check_shell({"bash": 0, "bash_failed": 3})
    assert capsys.readouterr().out.count("::warning::") == 1


GOOD = {"internet": 200, "denied": {"https://x.org/": "refused: deny list"},
        "direct": "OSError", "secret_names": [],
        "files": {"/repo": "PermissionError"}, "siblings": ["forecast-run-me"],
        "processes": 3, "escaped": [], "own": "WROTE"}


@pytest.mark.parametrize("change", [
    {}, {"internet": "URLError"}, {"denied": {"http://169.254.169.254/": 400}},
    {"direct": "CONNECTED"},
    {"secret_names": ["X"]}, {"files": {"/repo": "READ"}}, {"siblings": ["forecast-run-other"]},
    {"processes": 150}, {"escaped": ["/usr/x"]}, {"own": "OSError"}])
def test_the_selftest_names_every_open_wall(change):
    assert bool(code_tools.problems({**GOOD, **change}, "forecast-run-me")) == bool(change)


def test_large_calculations_are_shrunk_to_fit_the_trace(tmp_path: Path):
    step = {"ok": True, "code": "c" * 1200, "output": "o" * 800}
    doc = {"calls": [{"reasoning": "r" * 6000, "calculations": [dict(step) for _ in range(12)]}
                     for _ in range(3)]}
    run_bot.write_trace(tmp_path / "t.json", doc)
    assert (tmp_path / "t.json").stat().st_size <= run_bot.MAX_TRACE_BYTES


def test_forecasting_sites_are_denied_with_their_subdomains():
    assert run_bot.denied_domains(run_bot.TEST_DISALLOWED) == [
        "metaculus.com", "*.metaculus.com"]
    assert "*.polymarket.com" in run_bot.denied_domains(run_bot.BLIND_DISALLOWED)
