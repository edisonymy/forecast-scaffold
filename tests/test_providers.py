"""Provider routing (subscription vs OpenRouter) and benchmark scoring math."""

from __future__ import annotations

import json
import math
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from forecast_scaffold.core import ForecastRecord

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bot"))
sys.path.insert(0, str(ROOT / "bench"))

import fetch_set  # noqa: E402
import report  # noqa: E402
import run_bot  # noqa: E402


class TestAgentEnvironment:
    def test_subscription_strips_secrets_and_endpoint_overrides(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name in run_bot._SECRETS_TO_HIDE:
            monkeypatch.setenv(name, "sekrit")
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "oauth-tok")
        monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://some-gateway.example")
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "gateway-tok")
        env = run_bot.agent_environment("subscription")
        for name in run_bot._SECRETS_TO_HIDE:
            assert name not in env
        # the CLI's own credential stays: claude authenticates itself with it
        assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "oauth-tok"
        # inherited endpoint overrides must not redirect the subscription path
        assert "ANTHROPIC_BASE_URL" not in env
        assert "ANTHROPIC_AUTH_TOKEN" not in env

    def test_subscription_drops_empty_api_key_keeps_real_one(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "")
        assert "ANTHROPIC_API_KEY" not in run_bot.agent_environment("subscription")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "real-key")  # documented API-billing opt-in
        assert run_bot.agent_environment("subscription")["ANTHROPIC_API_KEY"] == "real-key"

    def test_openrouter_maps_key_and_neutralizes_conflicts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "oauth-tok")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "real-api-key")
        env = run_bot.agent_environment("openrouter")
        # via the loopback shim (bot/or_proxy.py), never straight to OpenRouter
        assert env["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
        # helper model left at the CLI default (the shim maps its name), as on subscription
        assert "ANTHROPIC_DEFAULT_HAIKU_MODEL" not in env
        assert env["ANTHROPIC_AUTH_TOKEN"] == "sk-or-test"
        # an inherited real key would out-rank the auth token and bill the API account
        assert env["ANTHROPIC_API_KEY"] == ""
        assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
        assert "OPENROUTER_API_KEY" not in env  # re-enters only as ANTHROPIC_AUTH_TOKEN

    def test_openrouter_without_key_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
            run_bot.agent_environment("openrouter")


class TestOpenrouterModelCmd:
    def test_bare_model_id_gets_anthropic_prefix(self) -> None:
        cmd = run_bot.openrouter_model_cmd("claude -p --model claude-sonnet-5 --output-format json")
        assert "--model anthropic/claude-sonnet-5" in cmd

    def test_existing_slug_untouched(self) -> None:
        # compare parsed tokens: shlex.join may quote (e.g. a ~) without changing meaning
        for slug in ("anthropic/claude-sonnet-5", "~anthropic/claude-sonnet-latest"):
            cmd = run_bot.openrouter_model_cmd(f"claude -p --model {slug}")
            tokens = shlex.split(cmd)
            assert tokens[tokens.index("--model") + 1] == slug

    def test_no_model_flag_is_a_noop(self) -> None:
        assert run_bot.openrouter_model_cmd("claude -p") == "claude -p"

    @pytest.mark.parametrize(("model", "slug"), [
        # Anthropic dashes a minor version; OpenRouter dots it. A wrong slug is silent.
        ("claude-opus-5-6", "anthropic/claude-opus-5.6"),
        ("claude-opus-5-5", "anthropic/claude-opus-5.5"),
        ("claude-haiku-4-5", "anthropic/claude-haiku-4.5"),
        ("claude-opus-5", "anthropic/claude-opus-5"),
        ("claude-sonnet-5", "anthropic/claude-sonnet-5"),
        # a date suffix is not a minor version: never dot it
        ("claude-haiku-4-5-20251001", "anthropic/claude-haiku-4-5-20251001"),
    ])
    def test_minor_version_uses_openrouters_dot(self, model: str, slug: str) -> None:
        assert run_bot.openrouter_model_slug(model) == slug
        tokens = shlex.split(run_bot.openrouter_model_cmd(f"claude -p --model {model}"))
        assert tokens[tokens.index("--model") + 1] == slug


class TestOpenrouterCreditCap:
    def test_replaces_duplicate_flags_with_current_remainder(self) -> None:
        cmd = run_bot.with_credit_cap(
            "claude -p --max-budget-usd 9 --max-budget-usd=8", 1.25
        )
        tokens = shlex.split(cmd)
        assert tokens.count("--max-budget-usd") == 1
        assert not any(token.startswith("--max-budget-usd=") for token in tokens)
        assert tokens[tokens.index("--max-budget-usd") + 1] == "1.25"

    def test_preserves_stricter_operator_cap(self) -> None:
        cmd = run_bot.with_credit_cap("claude -p --max-budget-usd 0.40", 1.25)
        tokens = shlex.split(cmd)
        assert tokens.count("--max-budget-usd") == 1
        assert tokens[tokens.index("--max-budget-usd") + 1] == "0.40000000000000002"

    @pytest.mark.parametrize(
        "stdout",
        [
            json.dumps({"result": "answer", "total_cost_usd": 0}),
            "plain unpriced answer",
        ],
    )
    def test_openrouter_unpriced_success_is_marked_unknown(
        self, monkeypatch: pytest.MonkeyPatch, stdout: str
    ) -> None:
        monkeypatch.setattr(run_bot, "agent_environment", lambda provider: {})
        monkeypatch.setattr(
            run_bot.subprocess,
            "run",
            lambda *args, **kwargs: SimpleNamespace(
                returncode=0, stdout=stdout, stderr=""
            ),
        )
        _, cost, _ = run_bot.run_agent(
            "claude -p", "prompt", None, 30, provider="openrouter",
            strict_metering=True,
        )
        assert cost == run_bot.UNKNOWN_METERED_COST

    def test_exit_zero_error_envelope_is_a_failed_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(run_bot, "agent_environment", lambda provider: {})
        stdout = json.dumps({"is_error": True, "result": "Credit balance is too low"})
        monkeypatch.setattr(
            run_bot.subprocess, "run",
            lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=stdout, stderr=""),
        )
        with pytest.raises(RuntimeError, match=r"^agent failed \(0\): Credit balance"):
            run_bot.run_agent("claude -p", "prompt", None, 30)

    @pytest.mark.parametrize("exc", [
        OSError(8, "Exec format error", "claude"),  # 2026-11-17: half-installed CLI
        FileNotFoundError(2, "No such file or directory", "claude"),
    ])
    def test_agent_that_cannot_launch_is_a_provider_failure(
        self, monkeypatch: pytest.MonkeyPatch, exc: OSError
    ) -> None:
        # A broken/missing CLI binary is infra, not the question's fault: it must surface
        # as "agent failed" (provider_error -> exit 75 -> fallback) and never reach the
        # generic handler that writes the question into the backoff ledger.
        monkeypatch.setattr(run_bot, "agent_environment", lambda provider: {})

        def boom(*args: object, **kwargs: object) -> None:
            raise exc

        monkeypatch.setattr(run_bot.subprocess, "run", boom)
        with pytest.raises(RuntimeError, match=r"^agent failed \(launch\): "):
            run_bot.run_agent("claude -p", "prompt", None, 30)

    def test_failed_call_detail_leads_with_the_envelope_message(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(run_bot, "agent_environment", lambda provider: {})
        stdout = json.dumps({"is_error": True, "usage": {"x": "y" * 800},
                             "result": "You've hit your limit"})
        monkeypatch.setattr(
            run_bot.subprocess, "run",
            lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=stdout, stderr=""),
        )
        with pytest.raises(RuntimeError, match=r"^agent failed \(1\): You've hit your limit"):
            run_bot.run_agent("claude -p", "prompt", None, 30)

    @pytest.mark.parametrize(
        ("message", "transient"),
        [
            ("POST /questions/forecast/ -> HTTP 503: down", True),
            ("GET /posts/ -> HTTP 429: slow down", True),
            ("POST /questions/forecast/ -> [Errno 104] Connection reset", True),
            ("POST /questions/forecast/ -> HTTP 400: CDF Invalid", False),
        ],
    )
    def test_transient_platform_errors_do_not_strike_the_ledger(
        self, message: str, transient: bool
    ) -> None:
        assert run_bot.is_transient_platform_error(run_bot.MetaculusError(message)) is transient
        assert run_bot.is_transient_platform_error(ValueError(message)) is False

    @pytest.mark.parametrize(
        ("stdout", "expected"),
        [
            (json.dumps({"result": "answer", "total_cost_usd": 0}), 0.10),
            ("plain unpriced answer", 0.0),
        ],
    )
    def test_shared_run_agent_default_never_leaks_unknown_cost_sentinel(
        self, monkeypatch: pytest.MonkeyPatch, stdout: str, expected: float
    ) -> None:
        monkeypatch.setattr(run_bot, "agent_environment", lambda provider: {})
        monkeypatch.setattr(
            run_bot.subprocess,
            "run",
            lambda *args, **kwargs: SimpleNamespace(
                returncode=0, stdout=stdout, stderr=""
            ),
        )
        _, cost, _ = run_bot.run_agent(
            "claude -p", "prompt", None, 30, provider="openrouter"
        )
        assert cost == expected


@pytest.mark.parametrize("budget", ["nan", "inf", "-1", "0"])
def test_openrouter_cli_rejects_non_hard_budget(budget: str) -> None:
    with pytest.raises(SystemExit):
        run_bot.main(["--post", "1", "--provider", "openrouter", "--budget", budget])


class TestPrimaryModel:
    """The model tag must be a single clean id so `score --by model` groups cleanly —
    not the CLI's helper models joined together (the ablation's polluted tag bug)."""

    CMD = "claude -p --model claude-fable-5 --output-format json"

    def test_requested_model_wins_over_helper(self) -> None:
        usage = {"claude-fable-5": {"outputTokens": 900},
                 "claude-haiku-4-5-20251001": {"outputTokens": 40}}
        assert run_bot._primary_model(usage, self.CMD) == "claude-fable-5"

    def test_dated_key_matches_by_prefix(self) -> None:
        usage = {"claude-fable-5-20260115": {"outputTokens": 900},
                 "claude-haiku-4-5-20251001": {"outputTokens": 40}}
        assert run_bot._primary_model(usage, self.CMD) == "claude-fable-5"

    def test_falls_back_to_max_tokens_when_flag_absent(self) -> None:
        usage = {"claude-sonnet-5": {"inputTokens": 5000, "outputTokens": 800},
                 "claude-haiku-4-5-20251001": {"inputTokens": 100, "outputTokens": 20}}
        assert run_bot._primary_model(usage, "claude -p") == "claude-sonnet-5"

    def test_no_usage_falls_back_to_flag(self) -> None:
        assert run_bot._primary_model(None, self.CMD) == "claude-fable-5"
        assert run_bot._primary_model({}, self.CMD) == "claude-fable-5"


def test_record_carries_provider() -> None:
    record = ForecastRecord(question="Will X?", probability=0.4, provider="openrouter")
    assert record.provider == "openrouter"


class TestPooledRunHelpers:
    """Helpers for pooled independent runs: runs after the first can cycle models
    (tiers.*.run_models) for cross-model diversity."""

    def test_with_model_replaces_existing_flag(self) -> None:
        cmd = run_bot.with_model(
            "claude -p --model claude-sonnet-5 --output-format json", "claude-opus-4-8"
        )
        tokens = shlex.split(cmd)
        assert tokens[tokens.index("--model") + 1] == "claude-opus-4-8"
        assert "claude-sonnet-5" not in cmd

    def test_with_model_appends_when_absent(self) -> None:
        cmd = run_bot.with_model("claude -p", "claude-opus-4-8")
        assert cmd.endswith("--model claude-opus-4-8")

    def test_provider_field_defaults_absent(self) -> None:
        # additive schema field: old records without it must stay loadable
        assert ForecastRecord(question="Will X?").provider is None


class TestBenchScoring:
    def test_kl_zero_when_equal(self) -> None:
        assert report.kl_bernoulli(0.37, 0.37) == pytest.approx(0.0, abs=1e-12)

    def test_kl_known_value(self) -> None:
        expected = 0.75 * math.log(0.75 / 0.5) + 0.25 * math.log(0.25 / 0.5)
        assert report.kl_bernoulli(0.75, 0.5) == pytest.approx(expected)

    def test_logit_clamps_extremes(self) -> None:
        assert report.logit(0.0) == pytest.approx(math.log(0.001 / 0.999))
        assert report.logit(1.0) == pytest.approx(math.log(0.999 / 0.001))

    def test_gap_stats_hand_computed(self) -> None:
        stats = report.gap_stats([(0.5, 0.6), (0.5, 0.3)])
        assert stats["n"] == 2
        assert stats["mean_abs_dp"] == pytest.approx(0.15)
        assert stats["rms_dp"] == pytest.approx(math.sqrt((0.01 + 0.04) / 2))


class TestContractFidelity:
    def test_infer_excluded_by_default(self) -> None:
        # RAND/INFER contracts sit behind a login: unverifiable -> not scored by default.
        assert "infer" not in fetch_set.DEFAULT_SOURCES
        assert set(fetch_set.DEFAULT_SOURCES) == {"metaculus", "manifold", "polymarket"}

    def test_unknown_source_contract_is_none(self) -> None:
        assert fetch_set.source_contract("infer", "123") is None

    def test_metaculus_contract_requires_token(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Without the token the criteria + fine print can't be verified at the source,
        # so the question must be excluded rather than scored against a paraphrase.
        monkeypatch.delenv("METACULUS_TOKEN", raising=False)
        assert fetch_set.source_contract("metaculus", "11045") is None


class TestReportAutoImputation:
    def test_gap_stats_bias_sign(self) -> None:
        stats = report.gap_stats([(0.5, 0.7), (0.5, 0.7)])
        assert stats["bias"] == pytest.approx(0.2)  # student above teacher -> positive

    def test_router_only_rows_impute_from_routed_tier(self, tmp_path, monkeypatch) -> None:
        set_file = tmp_path / "s.jsonl"
        set_file.write_text("{}", encoding="utf-8")
        results_dir = tmp_path / "results"
        results_dir.mkdir()
        monkeypatch.setattr(report, "RESULTS_DIR", results_dir)
        crowd = {"value": 0.5, "source": "manifold live", "at": "t"}
        rows = [
            {"qid": "q1", "source": "manifold", "question": "?", "tier": "medium",
             "effort": "medium", "probability": 0.30, "crowd": crowd, "cost_usd": 0.40,
             "model": "m", "provider": "subscription", "scaffold_version": "0.1.0"},
            {"qid": "q1", "source": "manifold", "question": "?", "tier": "auto",
             "effort": "medium (auto)", "router_only": True, "probability": None,
             "crowd": crowd, "cost_usd": 0.05, "model": "", "provider": "subscription",
             "scaffold_version": "0.1.0"},
        ]
        (results_dir / "s.results.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        assert report.main([str(set_file)]) == 0
        text = (results_dir / "s.report.md").read_text(encoding="utf-8")
        # auto row appears in the crowd table with medium's p (gap 0.2) and summed cost
        auto_line = next(line for line in text.splitlines() if line.startswith("| auto"))
        assert "0.200" in auto_line and "$0.45" in auto_line


class TestAuthRejectionAlert:
    def test_revoked_token_detected_quota_not(self) -> None:
        assert run_bot.is_auth_rejection(
            "agent failed (1): Failed to authenticate. API Error: 401 OAuth access token "
            "has been revoked.")
        assert not run_bot.is_auth_rejection("agent failed (1): You've hit your weekly limit")
        assert not run_bot.is_auth_rejection("API Error: 529 Overloaded")

    def test_alert_once_per_provider_names_the_fix(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        alerts = tmp_path / "alerts.txt"
        monkeypatch.setenv("OPS_ALERTS_FILE", str(alerts))
        monkeypatch.setattr(run_bot, "_AUTH_ALERTED", set())
        run_bot.alert_auth_rejected("subscription")
        run_bot.alert_auth_rejected("subscription")
        lines = alerts.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        assert "credential REJECTED" in lines[0] and "claude setup-token" in lines[0]
        assert "CLAUDE_CODE_OAUTH_TOKEN" in lines[0]


def test_zero_search_research_alerts_once(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    alerts = tmp_path / "alerts.txt"
    monkeypatch.setenv("OPS_ALERTS_FILE", str(alerts))
    monkeypatch.setattr(run_bot, "_SEARCH_ALERTED", set())
    run_bot.check_search_parity("openrouter", {"web_search": 7})
    assert not alerts.exists()
    run_bot.check_search_parity("openrouter", {"web_search": 0})
    run_bot.check_search_parity("openrouter", {"web_search": None})
    assert len(alerts.read_text(encoding="utf-8").splitlines()) == 1


def test_search_shim_report_alerts_on_many_skips(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    alerts = tmp_path / "alerts.txt"
    monkeypatch.setenv("OPS_ALERTS_FILE", str(alerts))
    run_bot.report_search_shim({"search_requests": 0, "search_without_tool_use": 0})
    run_bot.report_search_shim({"search_requests": 20, "search_without_tool_use": 2})
    assert not alerts.exists()
    run_bot.report_search_shim({"search_requests": 20, "search_without_tool_use": 9})
    assert "answered without searching" in alerts.read_text(encoding="utf-8")


def test_openrouter_env_bypasses_http_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("NO_PROXY", "internal.example")
    env = run_bot.agent_environment("openrouter")
    assert env["NO_PROXY"] == env["no_proxy"] == "internal.example,127.0.0.1"


class TestAgentSandbox:
    def test_agent_runs_outside_repo_with_only_the_skill(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict = {}

        def fake_run(cmd, **kwargs):
            seen.update(kwargs, cmd=cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        monkeypatch.setattr(run_bot.subprocess, "run", fake_run)
        run_bot.run_agent("claude -p", "prompt", None, 10)
        cwd = Path(seen["cwd"]).resolve()
        assert run_bot.ROOT.resolve() not in (cwd, *cwd.parents)
        assert (cwd / "skills" / "forecast" / "SKILL.md").is_file()
        assert not (cwd / "bot").exists()
        system = run_bot.build_system("medium", False, {})
        assert str(run_bot.agent_skill_dir() / "references") in system

    def test_repo_deny_survives_the_command_line(self) -> None:
        cmd = (f"claude -p --disallowed-tools {shlex.quote(run_bot.ALWAYS_DISALLOWED)}")
        args = shlex.split(cmd)
        assert args[args.index("--disallowed-tools") + 1] == run_bot.ALWAYS_DISALLOWED
        assert run_bot._REPO_DENY in run_bot.ALWAYS_DISALLOWED
        assert run_bot._REPO_DENY.startswith("Read(//")


class TestGroupQuestionText:
    POST = {"group_of_questions": {
        "resolution_criteria": "Resolves to GAAP diluted EPS as reported.",
        "fine_print": "Non-GAAP figures are ignored.", "description": "Earnings season.",
        "questions": [{"id": 1, "title": "EPS (Tesla)", "type": "numeric",
                       "resolution_criteria": "", "fine_print": "", "description": ""}]}}

    def test_group_subquestion_brief_carries_the_group_contract(self) -> None:
        question = self.POST["group_of_questions"]["questions"][0]
        brief = run_bot.build_brief(self.POST, question, None)
        assert "GAAP diluted EPS" in brief and "Non-GAAP figures are ignored" in brief
        assert "Earnings season." in brief

    def test_own_text_kept_after_group_text(self) -> None:
        question = {"resolution_criteria": "Tesla only."}
        text = run_bot.question_text(self.POST, question, "resolution_criteria")
        assert text == "Resolves to GAAP diluted EPS as reported.\n\nTesla only."
        assert run_bot.question_text({}, question, "resolution_criteria") == "Tesla only."
