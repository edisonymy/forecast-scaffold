"""Tests for the Manifold bot (bot/run_manifold.py) and scorer (bot/score_manifold.py).

Every API call and every agent call is stubbed — nothing here touches the network. Covered:
selection filters (bettor floor, close-time window, meme regex, diversity cap), the blind
brief hiding the price while the blind agent-cmd blocks manifold.markets, the sighted brief
carrying the price and the required judgment language, the divergence/stake gates, the
dry-run path never POSTing, both modes landing in the journal with a dry_run flag, and the
scorer's movement-toward math in both directions.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import shlex
import subprocess
import sys
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "bot"))

import run_bot  # noqa: E402
import run_manifold  # noqa: E402
import score_manifold  # noqa: E402

from forecast_scaffold.core import ForecastRecord, Journal  # noqa: E402

NOW_MS = 1_780_000_000_000  # a fixed "now" so close-time windows are deterministic
DAY_MS = run_manifold.DAY_MS


def mk(market_id: str = "m1", **over: Any) -> dict[str, Any]:
    """A market dict that passes every selection filter; override to exercise one filter."""
    base: dict[str, Any] = {
        "id": market_id,
        "question": "Will the Fed cut rates at the next meeting?",
        "outcomeType": "BINARY",
        "mechanism": "cpmm-1",
        "isResolved": False,
        "closeTime": NOW_MS + 10 * DAY_MS,
        "uniqueBettorCount": 100,
        "volume24Hours": 1000.0,
        "textDescription": "Resolves YES if the Fed lowers the target rate.",
        "groupSlugs": ["economics"],
        "probability": 0.40,
        "url": f"https://manifold.markets/x/{market_id}",
    }
    base.update(over)
    return base


# --------------------------------------------------------------------------- selection


def test_selection_happy_path_and_volume_ranking() -> None:
    markets = [
        mk("low", volume24Hours=10.0, groupSlugs=["a"]),
        mk("high", volume24Hours=9000.0, groupSlugs=["b"]),
        mk("mid", volume24Hours=500.0, groupSlugs=["c"]),
    ]
    picked = run_manifold.select_markets(markets, limit=10, now_ms=NOW_MS)
    assert [m["id"] for m in picked] == ["high", "mid", "low"]  # 24h-volume desc


def test_publication_blocked_by_deny_list_match_in_market_text() -> None:
    """[ADDED 2026-09-09] a market whose own question/description trips the private
    deny-list can be forecast but never published (2026-09-08: three runs, 72 rows lost)."""
    marker = "private" + "-marker-739"
    assert run_manifold.publication_blocked(mk(question=f"Will {marker} happen?"), marker)
    assert run_manifold.publication_blocked(
        mk(textDescription=f"Resolves on the {marker.upper()} figure"), marker
    )
    assert not run_manifold.publication_blocked(mk(), marker)
    # The exact pound sign is the guard's public-record exception, so it is not a block.
    symbol = chr(0xA3)
    assert not run_manifold.publication_blocked(mk(question=f"Over {symbol}1bn?"), symbol)
    assert run_manifold.publication_blocked(
        mk(question=f"Over {symbol}1bn for {marker}?"), f"{symbol}|{marker}"
    )
    # No pattern (local dev) disables the filter; an unusable pattern fails closed.
    assert not run_manifold.publication_blocked(mk(question=marker), "")
    assert run_manifold.publication_blocked(mk(), "(")


def test_gather_markets_skips_blocked_markets(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    marker = "private" + "-marker-739"
    listing = [mk("ok", volume24Hours=10.0), mk("bad", volume24Hours=9000.0)]
    monkeypatch.setattr(run_manifold, "search_markets", lambda n: listing)
    monkeypatch.setattr(
        run_manifold, "market_detail",
        lambda mid: {"textDescription": f"about {marker}"} if mid == "bad" else {},
    )
    monkeypatch.setenv("LEAK_PATTERNS", marker)
    picked = run_manifold.gather_markets(5, now_ms=NOW_MS)
    assert [m["id"] for m in picked] == ["ok"]
    out = capsys.readouterr().out
    assert "skip bad" in out and marker not in out


def test_selection_bettor_floor() -> None:
    # [AMENDED 2026-08-19] the floor is a tuning knob (50 -> 25 -> 15), so the boundary is
    # derived from MIN_BETTORS: one below is rejected, exactly at it is accepted.
    floor = run_manifold.MIN_BETTORS
    below = run_manifold.select_markets([mk(uniqueBettorCount=floor - 1)], 10, NOW_MS)
    at = run_manifold.select_markets([mk(uniqueBettorCount=floor)], 10, NOW_MS)
    assert below == [] and len(at) == 1


def test_selection_half_top_half_mid_band() -> None:
    # [AMENDED 2026-07-11] a batch is drawn half from the top of the volume ranking and half
    # from the mid-band (ranks limit..limit*4), skipping the upper-middle ranks between them.
    # 8 eligible markets, distinct tags, strictly descending volume; limit=4 -> top_k=2,
    # mid_k=2. Top band picks m0,m1; the mid band (candidates[4:16]) picks m4,m5; m2,m3 in the
    # gap are deliberately skipped.
    markets = [
        mk(f"m{i}", groupSlugs=[f"g{i}"], volume24Hours=float(100 - i)) for i in range(8)
    ]
    picked = run_manifold.select_markets(markets, limit=4, now_ms=NOW_MS)
    assert [m["id"] for m in picked] == ["m0", "m1", "m4", "m5"]


def test_selection_close_time_window() -> None:
    # Boundaries derive from the window constants — both ends are tuning knobs.
    too_soon = mk("soon", closeTime=NOW_MS + (run_manifold.CLOSE_MIN_DAYS - 1) * DAY_MS)
    too_far = mk("far", closeTime=NOW_MS + (run_manifold.CLOSE_MAX_DAYS + 1) * DAY_MS)
    no_close = mk("none", closeTime=None)
    in_window = mk("ok", closeTime=NOW_MS + (run_manifold.CLOSE_MAX_DAYS // 2) * DAY_MS)
    picked = run_manifold.select_markets(
        [too_soon, too_far, no_close, in_window], 10, NOW_MS
    )
    assert [m["id"] for m in picked] == ["ok"]


@pytest.mark.parametrize(
    "question",
    [
        "Will this market resolve YES by Friday?",
        "Will I finish writing my novel?",
        "Does my startup hit 1000 users?",
        "Will @manifoldbot tip me today?",
    ],
)
def test_selection_meme_regex_excludes(question: str) -> None:
    assert run_manifold.select_markets([mk(question=question)], 10, NOW_MS) == []


def test_selection_meme_regex_keeps_ordinary_questions() -> None:
    # "army" must not trip the \bmy rule; "will it" must not trip "will i".
    keep = mk(question="Will the army win the election and will it hold power?")
    assert len(run_manifold.select_markets([keep], 10, NOW_MS)) == 1


def test_selection_empty_criteria_excluded() -> None:
    assert run_manifold.select_markets([mk(textDescription="   ")], 10, NOW_MS) == []


def test_selection_non_binary_or_non_cpmm_excluded() -> None:
    multi = mk("multi", outcomeType="MULTIPLE_CHOICE")
    dpm = mk("dpm", mechanism="dpm-2")
    resolved = mk("done", isResolved=True)
    assert run_manifold.select_markets([multi, dpm, resolved], 10, NOW_MS) == []


def test_selection_diversity_cap() -> None:
    # More markets sharing one top tag than the cap allows; only DIVERSITY_CAP may be taken.
    # Counts derive from the constant so tuning the cap does not need a test edit.
    n = run_manifold.DIVERSITY_CAP + 2
    same = [
        mk(f"p{i}", groupSlugs=["politics"], volume24Hours=1000.0 - i)
        for i in range(n)
    ]
    picked = run_manifold.select_markets(same, limit=10, now_ms=NOW_MS)
    assert len(picked) == run_manifold.DIVERSITY_CAP
    # Kept the highest-volume ones (volume desc).
    assert [m["id"] for m in picked] == [
        f"p{i}" for i in range(run_manifold.DIVERSITY_CAP)
    ]


def test_selection_untagged_not_capped() -> None:
    untagged = [mk(f"u{i}", groupSlugs=[], volume24Hours=1000.0 - i) for i in range(5)]
    picked = run_manifold.select_markets(untagged, limit=10, now_ms=NOW_MS)
    assert len(picked) == 5  # no shared tag -> the cap never applies


def test_selection_limit_is_honored() -> None:
    markets = [mk(f"m{i}", groupSlugs=[f"g{i}"], volume24Hours=1000.0 - i) for i in range(6)]
    assert len(run_manifold.select_markets(markets, limit=2, now_ms=NOW_MS)) == 2


def test_gather_markets_excludes_fresh_pairs_before_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # [AMENDED 2026-07-20] markets with a fresh journaled pair are dropped BEFORE
    # enrichment/selection so the batch backfills with novel markets. Volume-ranked
    # selection is stable hour to hour: without this, every hourly run re-selected the
    # same saturated top-volume markets and skipped them all (zero pairs per run).
    listing = [
        mk(f"m{i}", groupSlugs=[f"g{i}"], volume24Hours=1000.0 - i) for i in range(6)
    ]
    monkeypatch.setattr(run_manifold, "search_markets", lambda pool: listing)
    monkeypatch.setattr(run_manifold, "market_detail", lambda mid: {})
    monkeypatch.setattr(run_manifold, "_now_ms", lambda: NOW_MS)

    # Without exclusion: limit=2 -> top band takes rank 0, mid band (ranks 2..8) takes m2.
    assert [m["id"] for m in run_manifold.gather_markets(2)] == ["m0", "m2"]
    # With the leaders excluded the ranking re-forms over novel markets only, so the batch
    # fills with the next eligible ones instead of selecting-then-skipping.
    picked = run_manifold.gather_markets(2, exclude={"m0", "m1"})
    assert [m["id"] for m in picked] == ["m2", "m4"]


# --------------------------------------------------------------------------- briefs


def test_blind_brief_hides_price_and_volume() -> None:
    market = mk(probability=0.37, volume24Hours=4242.0, uniqueBettorCount=321)
    brief = run_manifold.build_manifold_brief(market, sighted=False)
    assert "Market signals" not in brief
    assert "Current market probability" not in brief
    assert "0.37" not in brief and "4242" not in brief and "321" not in brief
    assert "Resolution criteria" in brief  # the contract is still there


def test_blind_agent_cmd_blocks_manifold() -> None:
    base = run_manifold.DEFAULT_AGENT_CMD
    blind_cmd = run_manifold.agent_cmd_for(base, blind=True)
    sighted_cmd = run_manifold.agent_cmd_for(base, blind=False)
    assert "manifold.markets" in blind_cmd
    assert "metaculus.com" in blind_cmd  # the whole aggregator block travels together
    assert "manifold.markets" not in sighted_cmd


def test_manifold_default_agent_model_is_sonnet_5() -> None:
    tokens = shlex.split(run_manifold.DEFAULT_AGENT_CMD)
    assert tokens[tokens.index("--model") + 1] == "claude-sonnet-5"


def test_with_credit_cap_replaces_caller_value() -> None:
    cmd = run_manifold.with_credit_cap(
        run_manifold.DEFAULT_AGENT_CMD + " --max-budget-usd 99", 1.2345678
    )
    tokens = shlex.split(cmd)
    assert tokens.count("--max-budget-usd") == 1
    i = tokens.index("--max-budget-usd")
    assert tokens[i + 1] == "1.234568"


def test_subscription_auth_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in run_manifold.METERED_AUTH_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    assert run_manifold.subscription_auth_error(require_oauth=False) is None
    assert "CLAUDE_CODE_OAUTH_TOKEN" in (
        run_manifold.subscription_auth_error(require_oauth=True) or ""
    )
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "test-oauth")
    assert run_manifold.subscription_auth_error(require_oauth=True) is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-metered-key")
    assert "ANTHROPIC_API_KEY" in (
        run_manifold.subscription_auth_error(require_oauth=True) or ""
    )


def test_manifold_key_strips_utf8_bom_from_env_and_keyfile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bom = chr(0xFEFF)
    monkeypatch.setenv("MANIFOLD_API_KEY", f" {bom}test-key\r\n")
    assert run_manifold.manifold_api_key() == "test-key"

    monkeypatch.delenv("MANIFOLD_API_KEY")
    keyfile = tmp_path / "key"
    keyfile.write_text("test-key\n", encoding="utf-8-sig")
    monkeypatch.setattr(run_manifold, "KEYFILE", keyfile)
    assert run_manifold.manifold_api_key() == "test-key"


def test_subscription_session_limit_detection_is_narrow() -> None:
    quota = RuntimeError(
        'agent failed (1): {"api_error_status":429,"result":"session limit; resets later"}'
    )
    assert run_manifold.is_subscription_session_limit_error(quota) is True
    assert run_manifold.is_subscription_session_limit_error(
        RuntimeError('agent failed (1): {"api_error_status":429,"result":"rate limited"}')
    ) is False
    assert run_manifold.is_subscription_session_limit_error(
        RuntimeError("session limit text without a 429 envelope")
    ) is False
    # The CLI's own quota line, seen with no API call made (2026-09-26).
    cli = ("agent failed (1): You’ve hit your session limit · resets 12:50pm (UTC) | "
           '{"duration_api_ms":0,"stop_reason":"stop_sequence","total_cost_usd":0}')
    assert run_manifold.is_subscription_session_limit_error(RuntimeError(cli)) is True
    assert run_manifold.is_subscription_session_limit_error(
        RuntimeError(cli.replace("’", "'"))
    ) is True
    assert run_manifold.is_subscription_session_limit_error(
        RuntimeError("You've hit your session limit")  # no reset clause: stays red
    ) is False


def test_claude_budget_cap_detection_is_narrow() -> None:
    capped = RuntimeError(
        'agent failed (1): {"type": "result", '
        '"subtype": "error_max_budget_usd", "is_error": true, "num_turns": 2'
    )
    assert run_manifold.is_claude_budget_cap_error(capped) is True
    assert run_manifold.is_claude_budget_cap_error(
        RuntimeError(
            'agent failed (1): {"type":"result","subtype":"error_invalid_request",'
            '"is_error":true}'
        )
    ) is False
    assert run_manifold.is_claude_budget_cap_error(
        RuntimeError('malformed output mentions error_max_budget_usd')
    ) is False
    assert run_manifold.is_claude_budget_cap_error(
        subprocess.TimeoutExpired("claude", 60)
    ) is False


def test_sighted_brief_has_price_and_judgment_language() -> None:
    market = mk(probability=0.37, volume24Hours=4242.0, uniqueBettorCount=321)
    brief = run_manifold.build_manifold_brief(market, sighted=True)
    assert "Current market probability: 0.37" in brief
    assert "4242" in brief and "321" in brief
    # The v0.4.11 crowd-signals framing, adapted: REQUIRED step, a judgment call, and the
    # herding-vs-informed dichotomy the agent must resolve in reasoning.
    assert "REQUIRED" in brief
    assert "judgment call" in brief
    assert "herding" in brief
    assert "SAME contract" in brief


# --------------------------------------------------------------------------- bet gate


def test_decide_bet_divergence_gate() -> None:
    # [AMENDED 2026-07-20] the divergence floor is 0.03 (was 0.05, before that 0.08).
    # Below threshold (0.02 < 0.03) -> no bet.
    assert run_manifold.decide_bet(
        0.52, 0.50, 25, balance=1000, already_positioned=False
    ) is None
    # Exactly at the 0.03 threshold -> a bet.
    at = run_manifold.decide_bet(0.53, 0.50, 25, balance=1000, already_positioned=False)
    assert at == {"outcome": "YES", "stake": 25.0}
    # Above threshold, forecast higher -> YES.
    up = run_manifold.decide_bet(0.60, 0.50, 25, balance=1000, already_positioned=False)
    assert up == {"outcome": "YES", "stake": 25.0}
    # Forecast lower -> NO.
    down = run_manifold.decide_bet(0.30, 0.50, 25, balance=1000, already_positioned=False)
    assert down == {"outcome": "NO", "stake": 25.0}


def test_phase2_entry_gate_stays_outside_convergence_exit_band() -> None:
    # Phase 2 uses hysteresis: the entry edge must sit strictly OUTSIDE the convergence-exit
    # band, or a fresh position would immediately qualify for its own exit and churn fees.
    # The band relationship is the invariant; the exact entry number is a tuning knob, so
    # both cases below are derived from the constant rather than hard-coded.
    entry = run_manifold.PHASE2_ENTRY_DIVERGENCE
    assert entry > run_manifold.CONVERGENCE_BAND
    just_under = round(entry - 0.005, 4)
    assert run_manifold.decide_bet(
        0.50 + just_under, 0.50, 25, balance=1000, already_positioned=False,
        divergence_threshold=entry,
    ) is None
    assert run_manifold.decide_bet(
        0.50 + entry, 0.50, 25, balance=1000, already_positioned=False,
        divergence_threshold=entry,
    ) == {"outcome": "YES", "stake": 25.0}


def test_holding_return_is_side_fixed_not_divergence_picked() -> None:
    # Held YES at 0.90 with our forecast 0.94: 4.4% left. Held NO on the same numbers is
    # negative — the side comes from the position, not from which way we diverge.
    assert abs(run_manifold.holding_return(0.94, 0.90, "YES") - (0.94 / 0.90 - 1)) < 1e-9
    assert run_manifold.holding_return(0.94, 0.90, "NO") < 0
    # A winner that ran most of the way to our forecast has little left to earn...
    assert run_manifold.holding_return(0.80, 0.78, "YES") < 0.08
    # ...while a position the market moved AGAINST us still shows a big remaining return,
    # which is why harvest never touches it (that is the re-forecast path's job).
    assert run_manifold.holding_return(0.80, 0.40, "YES") > 0.9
    assert run_manifold.holding_return(0.5, 0.0, "YES") is None
    assert run_manifold.holding_return(0.5, 1.0, "NO") is None


class TestSizeAgainstBook:
    """Ask the book before trading: dry-run the order, price the real fill, cap the impact."""

    @staticmethod
    def _sim(depth: float, avg_price: float = 0.31, before: float = 0.30) -> Any:
        def simulate(amount: float) -> dict[str, Any]:
            return {"probBefore": before, "probAfter": before + amount / depth,
                    "shares": amount / avg_price, "amount": amount}
        return simulate

    def test_fill_price_beats_the_quote_as_the_ev_basis(self) -> None:
        # 100 mana buying 250 shares averages 0.40/share, whatever the quote said.
        fill = {"amount": 100.0, "shares": 250.0}
        assert run_manifold.fill_price(fill) == pytest.approx(0.40)
        # YES at an average 0.40 with our p at 0.50 returns 25%, not the quote-based number.
        assert run_manifold.fill_expected_return(0.50, fill, "YES") == pytest.approx(0.25)
        # NO pays out on 1 - p_us.
        assert run_manifold.fill_expected_return(0.50, fill, "NO") == pytest.approx(0.25)
        assert run_manifold.fill_price({"amount": 10.0, "shares": 0}) is None
        assert run_manifold.fill_expected_return(0.5, {"shares": 1.0}, "YES") is None

    def test_price_impact_reads_the_simulated_move(self) -> None:
        assert run_manifold.price_impact(
            {"probBefore": 0.30, "probAfter": 0.34}) == pytest.approx(0.04)
        assert run_manifold.price_impact({"probBefore": 0.30}) is None

    def test_kelly_is_taken_at_the_fill_price_not_the_quote(self) -> None:
        # Same forecast, two prices: paying more per share must size smaller. Sizing off the
        # quote would give the thin-book bet the LARGER stake, which is backwards.
        at_quote = run_manifold.kelly_stake_at_price(0.60, 0.40, "YES", 1000.0)
        at_fill = run_manifold.kelly_stake_at_price(0.60, 0.50, "YES", 1000.0)
        assert at_fill < at_quote
        # No edge left at the fill price -> no stake at all.
        assert run_manifold.kelly_stake_at_price(0.60, 0.60, "YES", 1000.0) == 0.0
        # NO folds the side into the win probability: our 0.40 means NO wins with 0.60.
        assert run_manifold.kelly_stake_at_price(
            0.40, 0.40, "NO", 1000.0) == pytest.approx(at_quote)
        assert run_manifold.kelly_stake_at_price(0.6, 0.0, "YES", 1000.0) == 0.0

    def test_deep_book_keeps_full_size(self) -> None:
        # Fill ~= quote, so the fixed point does not move the Kelly-seeded stake.
        got = run_manifold.size_against_book(
            "k", "m", "YES", 100.0, 0.90, 5000.0, simulate=self._sim(depth=50_000.0))
        assert got is not None and got[0] == 100.0

    def test_thin_book_converges_to_a_smaller_stake(self) -> None:
        got = run_manifold.size_against_book(
            "k", "m", "YES", 100.0, 0.90, 5000.0, simulate=self._sim(depth=1000.0))
        assert got is not None
        stake, fill = got
        # Sized down, still worth trading, and inside the impact cap at the size we send.
        assert run_manifold.KELLY_STAKE_FLOOR <= stake < 100.0
        assert run_manifold.price_impact(fill) <= run_manifold.MAX_PRICE_IMPACT
        assert run_manifold.fill_expected_return(0.90, fill, "YES") >= (
            run_manifold.MIN_EXPECTED_RETURN)

    def test_no_size_qualifies_returns_none(self) -> None:
        # Every candidate moves the price too far, so there is no size worth trading.
        assert run_manifold.size_against_book(
            "k", "m", "YES", 100.0, 0.90, 5000.0, simulate=self._sim(depth=100.0)) is None

    def test_edge_that_only_exists_at_the_quote_is_rejected(self) -> None:
        # Our p is 0.32 and the quote 0.30 — but the fill averages 0.31, so the real return
        # is ~3%, under the 8% bar. Quote-based EV would have called this a trade.
        assert run_manifold.size_against_book(
            "k", "m", "YES", 100.0, 0.32, 5000.0, simulate=self._sim(depth=1e9)) is None

    def test_simulation_failure_never_bets_blind(self) -> None:
        def boom(amount: float) -> dict[str, Any]:
            raise RuntimeError("api down")
        assert run_manifold.size_against_book(
            "k", "m", "YES", 100.0, 0.90, 5000.0, simulate=boom) is None

    def test_never_simulates_below_the_stake_floor(self) -> None:
        calls: list[float] = []

        def simulate(amount: float) -> dict[str, Any]:
            calls.append(amount)
            return self._sim(depth=1.0)(amount)  # always over the impact cap

        assert run_manifold.size_against_book(
            "k", "m", "YES", 20.0, 0.90, 5000.0, simulate=simulate) is None
        assert all(a >= run_manifold.KELLY_STAKE_FLOOR for a in calls)

    @staticmethod
    def _book(liquidity: float, p0: float = 0.40, seen: list[float] | None = None) -> Any:
        """Constant-product NO-side fill for a book of the given liquidity."""
        def simulate(amount: float) -> dict[str, Any]:
            if seen is not None:
                seen.append(amount)
            n = liquidity / ((1 - p0) / p0) ** 0.5
            y = n * (1 - p0) / p0
            y2, n2 = y + amount, n + amount
            shares = n2 - (y * n) / y2
            return {"probBefore": p0, "probAfter": (n2 - shares) / (y2 + n2 - shares),
                    "shares": shares, "amount": amount}
        return simulate

    def test_press_secretary_replay_sizes_down_to_the_floor(self) -> None:
        """The real losing trade: 115 mana of NO into an M100 book, our p 0.29 vs a 0.40
        quote. It filled at ~0.744 for 25pts of impact — about -5% EV where the bot recorded
        +18%, and it lost 16 mana. The rebuilt path must walk down and land on a size that
        actually passes both gates rather than either sending it or giving up."""
        seen: list[float] = []
        got = run_manifold.size_against_book(
            "k", "presssec", "NO", 115.0, 0.29, 2458.0, simulate=self._book(100.0, seen=seen))
        assert got is not None
        stake, fill = got
        assert stake == run_manifold.KELLY_STAKE_FLOOR
        assert run_manifold.price_impact(fill) <= run_manifold.MAX_PRICE_IMPACT
        assert run_manifold.fill_expected_return(0.29, fill, "NO") >= (
            run_manifold.MIN_EXPECTED_RETURN)
        # Stepped down rather than jumping, and never probed under the floor. Each step is
        # at least a halving EXCEPT the last, which clamps to the floor instead of stepping
        # past it — that clamp is what turns this from "no trade" into a 10-mana trade.
        assert len(seen) > 1
        assert all(a >= run_manifold.KELLY_STAKE_FLOOR for a in seen)
        assert all(
            b <= a / 2 * 1.001 or b == run_manifold.KELLY_STAKE_FLOOR
            for a, b in zip(seen, seen[1:], strict=False)
        )
        assert seen[-1] == run_manifold.KELLY_STAKE_FLOOR
        assert seen == sorted(seen, reverse=True)

    def test_book_too_thin_even_at_the_floor_is_refused(self) -> None:
        # The floor being the last probe is not a licence to always trade: a book that cannot
        # absorb even 10 mana inside the impact cap still gets nothing.
        assert run_manifold.size_against_book(
            "k", "x", "NO", 115.0, 0.29, 2458.0, simulate=self._book(20.0)) is None

    def test_sizing_sequence_is_non_increasing(self) -> None:
        # The invariant that makes the fixed point terminate: a bigger order never fills
        # better, so each round may only shrink the candidate.
        seen: list[float] = []

        def simulate(amount: float) -> dict[str, Any]:
            seen.append(amount)
            return self._sim(depth=2000.0)(amount)

        run_manifold.size_against_book(
            "k", "m", "YES", 200.0, 0.75, 5000.0, simulate=simulate)
        assert seen == sorted(seen, reverse=True)


def test_exit_bar_sits_below_the_entry_bar_by_the_switching_cost() -> None:
    # The gap between entering (+8%) and exiting (<4%) is the round-trip transaction cost,
    # not a free parameter. Equal bars made every marginal entry born harvestable, which is
    # what churned the Wisconsin position 42 minutes after buying it.
    assert run_manifold.HARVEST_MIN_RETURN < run_manifold.MIN_EXPECTED_RETURN
    kw = dict(balance=1000.0, already_positioned=False,
              divergence_threshold=run_manifold.PHASE2_ENTRY_DIVERGENCE,
              min_expected_return=run_manifold.MIN_EXPECTED_RETURN)
    # A position entered at the entry bar must NOT be immediately harvestable: its remaining
    # return has to fall through the whole gap first.
    entered = run_manifold.decide_bet(0.54, 0.50, 25, **kw)
    assert entered == {"outcome": "YES", "stake": 25.0}
    just_bought = run_manifold.holding_return(0.54, 0.50, "YES")
    assert just_bought is not None and just_bought >= run_manifold.HARVEST_MIN_RETURN


class TestExitIsAffordable:
    """Selling is not free: unwinding walks the same curve entering does."""

    @staticmethod
    def _book(liquidity: float, p0: float = 0.25) -> Any:
        def simulate(amount: float) -> dict[str, Any]:
            n = liquidity / ((1 - p0) / p0) ** 0.5
            y = n * (1 - p0) / p0
            y2, n2 = y + amount, n + amount
            shares = n2 - (y * n) / y2
            return {"probBefore": p0, "probAfter": (n2 - shares) / (y2 + n2 - shares),
                    "shares": shares, "amount": amount}
        return simulate

    def test_deep_book_exit_is_affordable(self) -> None:
        assert run_manifold.exit_is_affordable(
            "k", "m", "NO", 100.0, simulate=self._book(50_000.0))

    def test_thin_book_exit_is_not(self) -> None:
        # The press-secretary case: ~100 mana of position in an M100 book.
        assert not run_manifold.exit_is_affordable(
            "k", "presssec", "NO", 100.0, simulate=self._book(100.0))

    def test_unpriceable_exit_is_not_sold(self) -> None:
        def boom(amount: float) -> dict[str, Any]:
            raise RuntimeError("api down")
        assert not run_manifold.exit_is_affordable("k", "m", "NO", 100.0, simulate=boom)


class TestHarvestSpentPositions:
    """Capital recycling when the exposure cap binds: hold to the same bar we enter at."""

    @staticmethod
    def _journal(
        tmp_path: Path, positions: list[tuple[str, str, float, float]],
        *, view_age_days: float = 0.0,
    ) -> Journal:
        """A position as the journal really holds it: the (older) sighted record that
        carried the bet, plus a newer sighted record from a later re-forecast.

        The bet record's probability is deliberately 0.99 — a value harvest must never use.
        In production the bet rides on a sighted record, so at entry it IS the latest view;
        what must win once a re-forecast exists is the NEWER record, and that is the whole
        point of ``latest_sighted_probability``."""
        journal = Journal(str(tmp_path / "manifold.jsonl"))
        now = datetime.now(UTC)
        bet_at = (now - timedelta(days=view_age_days + 2)).isoformat()
        view_at = (now - timedelta(days=view_age_days)).isoformat()
        for qid, outcome, stake, p_us in positions:
            journal.append(ForecastRecord(
                question=f"held {qid}", question_type="binary", probability=0.99, blind=False,
                forecast_at=bet_at,
                source={"platform": "manifold", "question_id": qid, "pair_id": f"p{qid}",
                        "mode": "sighted",
                        "bet": {"outcome": outcome, "stake": stake, "dry_run": False}},
            ))
            journal.append(ForecastRecord(
                question=f"held {qid}", question_type="binary", probability=p_us, blind=False,
                forecast_at=view_at,
                source={"platform": "manifold", "question_id": qid, "pair_id": f"r{qid}",
                        "mode": "sighted"},
            ))
        return journal

    def test_sells_spent_winners_and_frees_their_mana(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # spent: price ran to 0.78 against our 0.80 forecast -> ~2.6% left, under the bar.
        # live: market moved against us (0.40 vs 0.80) -> 100% left, must be untouched.
        journal = self._journal(tmp_path, [("spent", "YES", 120.0, 0.80),
                                           ("live", "YES", 90.0, 0.80)])
        prices = {"spent": 0.78, "live": 0.40}
        sold: list[tuple[str, str]] = []
        monkeypatch.setattr(
            run_manifold, "sell_position",
            lambda key, mid, outcome=None, shares=None: sold.append((mid, outcome)) or {},
        )
        freed, stale = run_manifold.harvest_spent_positions(
            journal.all(), journal, api_key="k",
            state_lookup=lambda q: {"resolved": False, "probability": prices[q]},
            exit_check=lambda *a: True,
        )
        assert sold == [("spent", "YES")]  # the live position was never sent to Manifold
        assert stale == []
        assert freed == 120.0
        exits = {r.source["question_id"]: ((r.source.get("bet") or {}).get("exit") or {})
                 .get("reason") for r in journal.all() if r.source.get("bet")}
        assert exits == {"spent": "harvest", "live": None}
        # The freed position no longer counts against the cap; the live one still does.
        assert run_manifold.open_exposure(journal.all()) == 90.0

    def test_caps_sells_per_run_worst_first(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Three spent positions, cap of 2: the two with the LEAST remaining return go first.
        journal = self._journal(tmp_path, [("a", "YES", 10.0, 0.80), ("b", "YES", 10.0, 0.80),
                                           ("c", "YES", 10.0, 0.80)])
        prices = {"a": 0.795, "b": 0.75, "c": 0.79}  # remaining: a ~0.6%, c ~1.3%, b ~6.7%
        monkeypatch.setattr(
            run_manifold, "sell_position", lambda *a, **k: {"betId": "x"},
        )
        run_manifold.harvest_spent_positions(
            journal.all(), journal, api_key="k",
            state_lookup=lambda q: {"resolved": False, "probability": prices[q]},
            max_sells=2, exit_check=lambda *a: True,
        )
        harvested = {r.source["question_id"] for r in journal.all()
                     if ((r.source.get("bet") or {}).get("exit") or {})
                     .get("reason") == "harvest"}
        assert harvested == {"a", "c"}

    def test_unreadable_market_keeps_its_capital(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        journal = self._journal(tmp_path, [("x", "YES", 50.0, 0.80)])
        monkeypatch.setattr(run_manifold, "sell_position", lambda *a, **k: {"betId": "x"})

        def boom(_qid: str) -> dict[str, Any]:
            raise RuntimeError("api down")

        assert run_manifold.harvest_spent_positions(
            journal.all(), journal, api_key="k", state_lookup=boom) == (0.0, [])
        assert (journal.all()[0].source["bet"].get("exit")) is None

    def test_stale_view_is_reforecast_not_sold(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Same numbers as the "spent winner" case, but our view is 3 days old. Pairing a
        # fresh price with a stale forecast is exactly how ordinary drift masquerades as
        # spent edge, so nothing may be sold — the id goes back for a re-forecast.
        journal = self._journal(tmp_path, [("spent", "YES", 120.0, 0.80)], view_age_days=3.0)
        sold: list[str] = []
        monkeypatch.setattr(
            run_manifold, "sell_position",
            lambda key, mid, outcome=None, shares=None: sold.append(mid) or {},
        )
        freed, stale = run_manifold.harvest_spent_positions(
            journal.all(), journal, api_key="k",
            state_lookup=lambda q: {"resolved": False, "probability": 0.78},
            exit_check=lambda *a: True,
        )
        assert (freed, stale, sold) == (0.0, ["spent"], [])
        assert (journal.all()[0].source["bet"].get("exit")) is None

    def test_uses_latest_view_not_the_frozen_entry_probability(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # _journal stamps 0.99 on the (older) bet record. Against a 0.78 price that frozen
        # number reads as +27% remaining (hold); the newer 0.80 view reads ~2.6% (sell), so
        # a pass that used the bet's own probability would wrongly keep the position.
        journal = self._journal(tmp_path, [("spent", "YES", 120.0, 0.80)])
        monkeypatch.setattr(run_manifold, "sell_position", lambda *a, **k: {"betId": "x"})
        freed, _ = run_manifold.harvest_spent_positions(
            journal.all(), journal, api_key="k",
            state_lookup=lambda q: {"resolved": False, "probability": 0.78},
            exit_check=lambda *a: True,
        )
        assert freed == 120.0


def test_expected_return_is_asymmetric_at_the_bounds() -> None:
    # The same 4-point gap: cheap side near a bound pays ~10x the expensive side.
    out, ret = run_manifold.expected_return(0.14, 0.10)
    assert out == "YES" and abs(ret - 0.40) < 1e-9
    out, ret = run_manifold.expected_return(0.94, 0.90)
    assert out == "YES" and abs(ret - 0.94 / 0.90 + 1.0) < 1e-9 and ret < 0.05
    out, ret = run_manifold.expected_return(0.86, 0.90)
    assert out == "NO" and abs(ret - 0.40) < 1e-9
    out, ret = run_manifold.expected_return(0.54, 0.50)
    assert out == "YES" and abs(ret - 0.08) < 1e-9


def test_phase2_ev_gate_rejects_toward_bound_duds_keeps_midpoint() -> None:
    kw = dict(balance=1000.0, already_positioned=False,
              divergence_threshold=run_manifold.PHASE2_ENTRY_DIVERGENCE,
              min_expected_return=run_manifold.MIN_EXPECTED_RETURN)
    # Midpoint behavior unchanged: a 4-point gap at 0.50 returns exactly 8% -> bets.
    assert run_manifold.decide_bet(0.54, 0.50, 25, **kw) == {"outcome": "YES", "stake": 25.0}
    # Toward-bound dud: 4-point gap buying YES at 0.90 returns 4.4% -> rejected.
    assert run_manifold.decide_bet(0.94, 0.90, 25, **kw) is None
    # Cheap side at the same price: 4-point gap on NO at 0.90 returns 40% -> bets.
    assert run_manifold.decide_bet(0.86, 0.90, 25, **kw) == {"outcome": "NO", "stake": 25.0}
    # The absolute floor still applies as hysteresis: high-EV but inside the exit band.
    assert run_manifold.decide_bet(0.11, 0.08, 25, **kw) is None
    # A degenerate price has no tradable other side.
    assert run_manifold.decide_bet(0.5, 0.0, 25, **kw) is None
    assert run_manifold.decide_bet(0.5, 1.0, 25, **kw) is None


def test_decide_bet_balance_floor_and_position_guard() -> None:
    assert run_manifold.decide_bet(
        0.90, 0.30, 25, balance=199, already_positioned=False
    ) is None
    assert run_manifold.decide_bet(
        0.90, 0.30, 25, balance=1000, already_positioned=True
    ) is None


# --------------------------------------------------------------------------- run loop


# The medium tier's min_sources floor is 3; the default stub payload clears it.
DEFAULT_SOURCES = ["https://example.com/a", "https://example.com/b", "https://example.com/c"]

# A still-open market state for stubbing score_manifold.fetch_market_state: live-path runs
# consult live state for the exposure cap, and a test must never let that hit the network.
OPEN_STATE = {"probability": 0.50, "resolved": False, "outcome": None}


def fenced(
    probability: float, market_read: str | None = "herding",
    sources: list[str] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "probability": probability,
        "reasoning": "stub reasoning",
        "reference_class": "past comparable cases",
        "base_rate": 0.4,
        "raw_draws": [probability],
        "sources": DEFAULT_SOURCES if sources is None else sources,
        "what_would_change_my_mind": ["new data"],
    }
    # A sighted payload carries a market_read (journaled as a preregistered hypothesis, no
    # longer a bet gate); the blind run ignores it. None simulates an agent that omitted the
    # required field (drives the repair path).
    if market_read is not None:
        payload["market_read"] = market_read
    return f"```json\n{json.dumps(payload)}\n```"


class ScriptedAgent:
    """Stands in for run_bot.run_agent. Returns a constant forecast; records calls."""

    def __init__(
        self, probability: float, market_read: str | None = "herding",
        sources: list[str] | None = None,
    ) -> None:
        self.probability = probability
        self.market_read = market_read
        self.sources = DEFAULT_SOURCES if sources is None else sources
        self.calls: list[dict[str, Any]] = []

    def __call__(self, cmd: str, prompt: str, system: str | None, timeout: int,
                 provider: str = "subscription") -> tuple[str, float, str]:
        self.calls.append({"cmd": cmd, "prompt": prompt, "system": system})
        return fenced(self.probability, self.market_read, self.sources), 0.01, "claude-sonnet-5"


class CostAgent(ScriptedAgent):
    """Valid forecasts with a scripted positive cost for budget-boundary tests."""

    def __init__(self, costs: list[float]) -> None:
        super().__init__(0.90)
        self.costs = costs

    def __call__(self, cmd: str, prompt: str, system: str | None, timeout: int,
                 provider: str = "subscription") -> tuple[str, float, str]:
        index = len(self.calls)
        self.calls.append({"cmd": cmd, "prompt": prompt, "system": system})
        return fenced(self.probability, self.market_read, self.sources), self.costs[index], (
            "claude-sonnet-5"
        )


class BetSpy:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, float]] = []
        self.simulations: list[tuple[str, str, float]] = []

    #: mana of stake per 1 probability point of impact — bigger book, smaller impact.
    depth: float = 5000.0
    avg_price: float = 0.31

    def _fill(self, amount: float) -> dict:
        """Shaped like Manifold's real POST /v0/bet response. Impact scales with size, which
        is the property the sizing logic exists to react to."""
        impact = amount / self.depth
        return {
            "probBefore": 0.30, "probAfter": round(0.30 + impact, 6),
            "shares": amount / self.avg_price, "amount": amount, "isFilled": True,
        }

    def __call__(
        self, api_key: str, market_id: str, outcome: str, amount: float,
        *, dry_run: bool = False,
    ) -> dict:
        # A dry run must never count as a placed bet: `calls` stays the record of real POSTs
        # so every existing assertion about betting behaviour keeps its meaning.
        if dry_run:
            self.simulations.append((market_id, outcome, amount))
            return self._fill(amount)
        self.calls.append((api_key, market_id, outcome, amount))
        return {"betId": "x", **self._fill(amount)}


def make_args(tmp_path: Path, **over: Any) -> argparse.Namespace:
    base = dict(
        limit=10, tier="medium", live=False, stake=25.0, max_bets=10,
        provider="subscription", timeout=60, agent_cmd=run_manifold.DEFAULT_AGENT_CMD,
        budget=run_manifold.MAX_CREDIT_BUDGET_USD, deadline_minutes=0.0,
        require_subscription_auth=False,
        journal=str(tmp_path / "manifold.jsonl"),
        phase_file=str(tmp_path / "manifold-phase.json"),
    )
    base.update(over)
    return argparse.Namespace(**base)


def seed_phase(tmp_path: Path, phase: int = 1, killed: bool = False) -> str:
    """Write a phase file so a test can run in a chosen phase (fresh runs start at phase 0)."""
    path = tmp_path / "manifold-phase.json"
    run_manifold.save_phase(path, {"phase": phase, "killed": killed, "history": []})
    return str(path)


def read_journal(path: str) -> list[dict[str, Any]]:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def test_run_rejects_non_subscription_before_any_work(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        run_bot, "load_config", lambda: pytest.fail("preflight must precede repo/network work")
    )
    assert run_manifold.run(make_args(tmp_path, provider="openrouter")) == 2


def test_run_rejects_budget_above_operator_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        run_bot, "load_config", lambda: pytest.fail("budget check must precede work")
    )
    assert run_manifold.run(
        make_args(tmp_path, budget=run_manifold.MAX_CREDIT_BUDGET_USD + 0.01)
    ) == 2


def test_run_requires_explicit_oauth_when_requested(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in run_manifold.METERED_AUTH_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(
        run_bot, "load_config", lambda: pytest.fail("auth check must precede work")
    )
    assert run_manifold.run(make_args(tmp_path, require_subscription_auth=True)) == 2


def test_run_cumulative_credit_cap_is_pair_atomic(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    markets = [mk("a", groupSlugs=["a"]), mk("b", groupSlugs=["b"])]
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: markets)
    agent = CostAgent([1.5, 1.5, 2.0])
    monkeypatch.setattr(run_bot, "run_agent", agent)
    monkeypatch.setattr(run_manifold, "place_bet", BetSpy())

    args = make_args(tmp_path, budget=5.0)
    assert run_manifold.run(args) == 0
    # First pair costs $3. The next blind call receives only the $2 remainder; after it uses
    # that allowance, no sighted call starts and no orphan half-pair is journaled.
    assert len(agent.calls) == 3
    caps = []
    for call in agent.calls:
        tokens = shlex.split(call["cmd"])
        i = tokens.index("--max-budget-usd")
        caps.append(float(tokens[i + 1]))
    assert caps == pytest.approx([5.0, 3.5, 2.0])
    rows = read_journal(args.journal)
    assert len(rows) == 2
    assert {r["source"]["question_id"] for r in rows} == {"a"}


def test_run_missing_cost_telemetry_reserves_cap_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    market = mk("unknown-cost")
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    agent = CostAgent([0.0])
    monkeypatch.setattr(run_bot, "run_agent", agent)
    monkeypatch.setattr(run_manifold, "place_bet", BetSpy())

    args = make_args(tmp_path, budget=5.0)
    assert run_manifold.run(args) == 1
    assert len(agent.calls) == 1
    assert not Path(args.journal).exists() or read_journal(args.journal) == []


def test_run_subscription_session_limit_defers_cleanly_and_reserves_cap(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market = mk("quota")
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])

    calls: list[str] = []

    def session_limited(
        cmd: str, prompt: str, system: str | None, timeout: int,
        provider: str = "subscription",
    ) -> tuple[str, float, str]:
        calls.append(cmd)
        raise RuntimeError(
            'agent failed (1): {"api_error_status":429,'
            '"result":"You have hit your session limit; resets later"}'
        )

    monkeypatch.setattr(run_bot, "run_agent", session_limited)
    args = make_args(tmp_path, budget=5.0)

    assert run_manifold.run(args) == 0
    assert len(calls) == 1
    assert "--max-budget-usd 5.000000" in calls[0]
    assert not Path(args.journal).exists() or read_journal(args.journal) == []
    output = capsys.readouterr().out
    assert "SUBSCRIPTION-DEFER" in output
    assert "credit usage accounted: $5.00 / $5.00" in output


def test_run_native_budget_cap_defers_green_and_keeps_completed_pairs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    markets = [mk("complete", groupSlugs=["a"]), mk("capped", groupSlugs=["b"])]
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: markets)

    calls: list[str] = []

    def cap_after_pair(
        cmd: str, prompt: str, system: str | None, timeout: int,
        provider: str = "subscription",
    ) -> tuple[str, float, str]:
        calls.append(cmd)
        if len(calls) == 3:
            raise RuntimeError(
                'agent failed (1): {"type":"result",'
                '"subtype":"error_max_budget_usd","is_error":true,"num_turns":2}'
            )
        return fenced(0.90), 0.50, "claude-sonnet-5"

    monkeypatch.setattr(run_bot, "run_agent", cap_after_pair)
    args = make_args(tmp_path, budget=5.0)

    assert run_manifold.run(args) == 0
    assert len(calls) == 3
    assert "--max-budget-usd 4.000000" in calls[-1]
    rows = read_journal(args.journal)
    assert len(rows) == 2
    assert {row["source"]["question_id"] for row in rows} == {"complete"}
    output = capsys.readouterr().out
    assert "BUDGET-DEFER: Claude --max-budget-usd cap reached" in output
    assert "credit usage accounted: $5.00 / $5.00 (unknown usage reserved)" in output


def test_run_generic_429_still_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        run_manifold, "gather_markets", lambda limit, **k: [mk("generic-429")]
    )

    def rate_limited(*args: Any, **kwargs: Any) -> tuple[str, float, str]:
        raise RuntimeError(
            'agent failed (1): {"api_error_status":429,"result":"rate limited"}'
        )

    monkeypatch.setattr(run_bot, "run_agent", rate_limited)
    assert run_manifold.run(make_args(tmp_path, budget=5.0)) == 1


def test_manifold_workflow_is_shut_down() -> None:
    """Operator decision 2026-11-19: the job is skipped whatever dispatches the workflow."""
    workflow = (ROOT / ".github" / "workflows" / "manifold.yml").read_text(encoding="utf-8")
    job = workflow.split("\njobs:\n  manifold:\n", 1)[1]
    first_key = next(line for line in job.splitlines() if not line.lstrip().startswith("#"))
    assert first_key == "    if: ${{ false }}"


def test_cloud_workflow_is_hourly_subscription_only_and_hard_capped() -> None:
    workflow = (ROOT / ".github" / "workflows" / "manifold.yml").read_text(
        encoding="utf-8"
    )
    lower = workflow.lower()
    assert "workflow_dispatch:" in workflow
    assert "schedule:" not in workflow
    assert "manifold-bot-kicker" in workflow
    assert "minute 17 UTC" in workflow
    assert 'not_before="2026-07-15T00:00:00Z"' in workflow
    gate = workflow.index("id: activation")
    # Find the first checkout, even if a later one has the expected pin.
    checkout = workflow.index("uses: actions/checkout@")
    assert gate < checkout  # no checkout, install, secrets, or spend before the gate
    step_blocks = workflow.split("\n      - ")[1:]
    activation_index = next(
        index for index, block in enumerate(step_blocks) if "id: activation" in block
    )
    post_gate = step_blocks[activation_index + 1 :]
    assert len(post_gate) == 11  # [AMENDED 2026-09-09] + the withheld-pairs artifact step
    for block in post_gate:
        assert "steps.activation.outputs.active == 'true'" in block
    assert "--provider subscription" in workflow
    # The exact cap is a tuning knob; that the run is HARD-capped, and capped low enough
    # that one hourly tick cannot run away with the subscription, is the invariant.
    budget = re.search(r"--budget (\d+(?:\.\d+)?)", workflow)
    assert budget is not None and 0 < float(budget.group(1)) <= 15
    assert "--deadline-minutes 45" in workflow
    assert "--require-subscription-auth" in workflow
    assert "set -o pipefail" in workflow
    assert "claude_code_oauth_token" in lower
    assert "manifold_api_key" in lower
    assert "leak_patterns" in lower
    assert "journal_leak_guard.py" in workflow
    assert "openrouter" not in lower
    assert "asknews" not in lower


def test_cloud_workflow_survives_a_job_that_dies_mid_flight() -> None:
    """A killed run must not lose a placed bet's journal line, or fail silently.

    On 2026-08-06 three consecutive hourly runs failed and filed no alert, because the
    only alert step greps a log the dead run never produced. These are the invariants
    that make the next such outage both recoverable and visible.
    """
    workflow = (ROOT / ".github" / "workflows" / "manifold.yml").read_text(
        encoding="utf-8"
    )
    # Start from current main: a queued tick's pinned SHA can carry a stale phase file.
    assert re.search(
        r"^      - uses: actions/checkout@[0-9a-f]{40} +# v4\.\d+\.\d+\n"
        r"        if: steps\.activation\.outputs\.active == 'true'\n"
        r"        with:\n"
        r"          ref: main$",
        workflow,
        re.MULTILINE,
    )
    # cancelled() is load-bearing: a timeout kill and a reclaimed runner are
    # cancellations, not failures, and failure() alone would skip both steps.
    assert workflow.count("(failure() || cancelled())") == 2
    # The journal survives as an artifact rather than dying with the runner.
    assert re.search(
        r"^        uses: actions/upload-artifact@[0-9a-f]{40} +# v4\.\d+\.\d+$",
        workflow,
        re.MULTILINE,
    )
    assert "unpublished-manifold-journal-${{ github.run_id }}" in workflow
    assert "bot/journal/manifold.jsonl" in workflow
    assert "bot/journal/manifold-phase.json" in workflow
    # Two independently deduped alert titles: a betting-disabled run and a dead job are
    # different problems, and one must never suppress the other's issue.
    assert 'title="Manifold bot: betting disabled while live"' in workflow
    assert 'title="Manifold bot needs attention"' in workflow
    assert workflow.count("gh issue list --state open") == 2


def test_run_dry_run_journals_both_modes_and_never_posts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    market = mk("mkt1", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)

    args = make_args(tmp_path)  # dry-run (live=False)
    assert run_manifold.run(args) == 0

    rows = read_journal(args.journal)
    assert len(rows) == 2  # one blind, one sighted
    by_mode = {r["source"]["mode"]: r for r in rows}
    assert by_mode["blind"]["blind"] is True
    assert by_mode["sighted"]["blind"] is False
    # Shared pair id links the two records.
    assert by_mode["blind"]["source"]["pair_id"] == by_mode["sighted"]["source"]["pair_id"]
    # Both carry the dry_run provenance flag and the market price at forecast time.
    assert all(r["dry_run"] is True for r in rows)
    assert by_mode["sighted"]["crowd"]["value"] == 0.30
    assert by_mode["sighted"]["crowd"]["shown_to_agent"] is True
    assert by_mode["blind"]["crowd"]["shown_to_agent"] is False
    # Divergence 0.90 vs 0.30 -> a would-be YES bet is journaled, but NOTHING was POSTed.
    bet = by_mode["sighted"]["source"]["bet"]
    assert bet["outcome"] == "YES" and bet["stake"] == 25.0 and bet["dry_run"] is True
    assert spy.calls == []  # dry-run never POSTs


def test_run_live_posts_and_respects_max_bets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    markets = [
        mk("a", probability=0.30, groupSlugs=["x"]),
        mk("b", probability=0.30, groupSlugs=["y"]),
    ]
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: markets)
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 5000.0)
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    seed_phase(tmp_path, phase=1)  # phase 0 would force dry-run; phase 1 flat-stakes live
    args = make_args(tmp_path, live=True, max_bets=1)
    assert run_manifold.run(args) == 0

    # Both markets diverge, but the per-run cap allows only one live bet.
    assert len(spy.calls) == 1
    assert spy.calls[0][1] == "a"  # first market
    rows = read_journal(args.journal)
    sighted = [r for r in rows if r["source"]["mode"] == "sighted"]
    with_bet = [r for r in sighted if "bet" in r["source"]]
    assert len(with_bet) == 1
    assert with_bet[0]["source"]["bet"]["dry_run"] is False
    # The stub response carried a betId, so the POST is provably filled.
    assert with_bet[0]["source"]["bet"]["status"] == "placed"
    # The fill is journalled [ADDED 2026-08-21]: probBefore->probAfter is the price our own
    # order moved, i.e. our realised slippage — the quantity the exit bar is set from. Only
    # named fields are kept (isFilled is not in the allowlist), and build_record must pass
    # the dict through — it rebuilds source["bet"] key by key, which silently dropped `fill`
    # the first time round.
    fill = with_bet[0]["source"]["bet"]["fill"]
    staked = with_bet[0]["source"]["bet"]["stake"]
    assert fill["probBefore"] == 0.30
    assert fill["probAfter"] == pytest.approx(0.30 + staked / spy.depth)
    assert fill["shares"] == pytest.approx(staked / spy.avg_price)
    assert "isFilled" not in fill
    assert all(r["dry_run"] is False for r in rows)  # live provenance


def test_run_skips_market_with_existing_position(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    market = mk("held", probability=0.30, groupSlugs=["z"])
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 5000.0)
    monkeypatch.setattr(score_manifold, "fetch_market_state", lambda mid: dict(OPEN_STATE))
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    # Pre-seed the journal with an existing bet on this market. The forecast_at is > 3 days
    # old so the re-forecast dedupe does NOT skip it — the position guard is what blocks the
    # bet here, not the fresh-pair skip.
    old = (datetime.now(UTC) - timedelta(days=10)).isoformat(timespec="seconds")
    journal = Journal(str(tmp_path / "manifold.jsonl"))
    journal.append(ForecastRecord(
        question="held market", question_type="binary", probability=0.5, forecast_at=old,
        source={"platform": "manifold", "question_id": "held", "pair_id": "old",
                "bet": {"outcome": "YES", "stake": 25, "dry_run": False}},
    ))

    seed_phase(tmp_path, phase=1)
    args = make_args(tmp_path, live=True)
    assert run_manifold.run(args) == 0
    assert spy.calls == []  # already positioned -> no new bet


def test_already_bet_ids_ignore_dry_run_and_count_unknown() -> None:
    # A dry-run would-be bet is not a position; a placed bet is; an "unknown"-status bet
    # (POST failed after send — may have filled) is guarded too.
    records = [
        mf_record("a", "sighted", 0.9, 0.4, market_id="paper",
                  bet={"outcome": "YES", "stake": 25, "dry_run": True}),
        mf_record("b", "sighted", 0.9, 0.4, market_id="real",
                  bet={"outcome": "YES", "stake": 25, "dry_run": False}),
        mf_record("c", "sighted", 0.9, 0.4, market_id="lost",
                  bet={"outcome": "YES", "stake": 25, "dry_run": False,
                       "status": "unknown"}),
    ]
    assert run_manifold.already_bet_market_ids(records) == {"real", "lost"}


def test_dry_run_bet_does_not_block_later_live_bet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A phase-0 paper bet journaled >3 days ago (so the fresh-pair dedupe is out of the way)
    # must NOT hold the position guard against a later live bet on the same market.
    market = mk("paper", probability=0.30, groupSlugs=["z"])
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 5000.0)
    monkeypatch.setattr(score_manifold, "fetch_market_state", lambda mid: dict(OPEN_STATE))
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    old = (datetime.now(UTC) - timedelta(days=10)).isoformat(timespec="seconds")
    journal = Journal(str(tmp_path / "manifold.jsonl"))
    journal.append(ForecastRecord(
        question="paper market", question_type="binary", probability=0.5, forecast_at=old,
        source={"platform": "manifold", "question_id": "paper", "pair_id": "old",
                "bet": {"outcome": "YES", "stake": 25, "dry_run": True}},
    ))

    seed_phase(tmp_path, phase=1)
    args = make_args(tmp_path, live=True)
    assert run_manifold.run(args) == 0
    assert len(spy.calls) == 1 and spy.calls[0][1] == "paper"  # the paper bet did not block


def test_bet_post_failure_journals_unknown_and_guards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A POST that raises may still have filled (timeout after fill): the bet is journaled
    # with status "unknown" so the market stays guarded and the stake stays in exposure.
    market = mk("tmo", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 5000.0)
    monkeypatch.setattr(score_manifold, "fetch_market_state", lambda mid: dict(OPEN_STATE))
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    sizer = BetSpy()

    def boom(
        api_key: str, market_id: str, outcome: str, amount: float,
        *, dry_run: bool = False,
    ) -> dict:
        # The pre-trade dry run succeeds (that is how the size was chosen); the real POST is
        # what times out. Failing both would exercise the simulate-failed skip instead.
        if dry_run:
            return sizer(api_key, market_id, outcome, amount, dry_run=True)
        raise RuntimeError("timeout after send")

    monkeypatch.setattr(run_manifold, "place_bet", boom)
    seed_phase(tmp_path, phase=1)
    args = make_args(tmp_path, live=True)
    assert run_manifold.run(args) == 0

    sighted = next(r for r in read_journal(args.journal) if r["source"]["mode"] == "sighted")
    bet = sighted["source"]["bet"]
    assert bet["status"] == "unknown" and bet["dry_run"] is False
    assert bet["outcome"] == "YES" and bet["stake"] == 25.0
    assert bet["p_market_at_bet"] == 0.30

    # The unknown-status stake counts toward exposure (conservative: it may have filled).
    assert run_manifold.open_exposure(list(Journal(args.journal))) == pytest.approx(25.0)

    # A second run must NOT re-bet the market even with the fresh-pair dedupe window forced
    # to 0 — the position guard alone holds it.
    monkeypatch.setattr(run_manifold, "recently_forecast_market_ids",
                        lambda records, **k: set())
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)
    assert run_manifold.run(args) == 0
    assert spy.calls == []


def test_bet_response_without_id_treated_as_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A 2xx body with no bet id is no proof of a fill: same conservative path as a raise.
    market = mk("noid", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 5000.0)
    sizer = BetSpy()
    monkeypatch.setattr(
        run_manifold, "place_bet",
        # Sizing dry-runs fine; the real POST returns a 2xx body with no bet id.
        lambda *a, dry_run=False, **k: sizer(*a, dry_run=True) if dry_run else {},
    )
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    seed_phase(tmp_path, phase=1)
    args = make_args(tmp_path, live=True)
    assert run_manifold.run(args) == 0
    sighted = next(r for r in read_journal(args.journal) if r["source"]["mode"] == "sighted")
    assert sighted["source"]["bet"]["status"] == "unknown"


def test_run_skips_market_with_fresh_pair(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A market whose journaled pair is < 3 days old is skipped before any forecast runs
    # (re-forecasting the same market every run wastes budget).
    market = mk("dup", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    agent = ScriptedAgent(0.90)
    monkeypatch.setattr(run_bot, "run_agent", agent)
    monkeypatch.setattr(run_manifold, "place_bet", BetSpy())

    now_iso = datetime.now(UTC).isoformat(timespec="seconds")
    journal = Journal(str(tmp_path / "manifold.jsonl"))
    for mode in ("blind", "sighted"):
        journal.append(ForecastRecord(
            question="dup market", question_type="binary", probability=0.5,
            blind=(mode == "blind"), forecast_at=now_iso,
            source={"platform": "manifold", "question_id": "dup", "pair_id": "fresh",
                    "mode": mode},
            crowd={"value": 0.30, "source": "manifold market",
                   "shown_to_agent": mode == "sighted"},
        ))

    args = make_args(tmp_path)
    assert run_manifold.run(args) == 0
    assert "skip (fresh pair exists)" in capsys.readouterr().out
    assert agent.calls == []               # the fresh market is never forecast again
    assert len(read_journal(args.journal)) == 2  # only the seeded pair; nothing appended


# --------------------------------------------------------------------------- scoring math


@pytest.mark.parametrize(
    "p_us,p_0,p_now,expected",
    [
        (0.90, 0.30, 0.50, +0.20),   # we're high; market rose toward us
        (0.90, 0.30, 0.20, -0.10),   # we're high; market fell away
        (0.10, 0.70, 0.50, +0.20),   # we're low; market fell toward us
        (0.10, 0.70, 0.90, -0.20),   # we're low; market rose away
    ],
)
def test_movement_toward_both_directions(
    p_us: float, p_0: float, p_now: float, expected: float
) -> None:
    assert score_manifold.movement_toward(p_us, p_0, p_now) == pytest.approx(expected)


def test_movement_toward_skips_low_divergence() -> None:
    assert score_manifold.movement_toward(0.72, 0.70, 0.90) is None


def test_bet_pnl_share_model() -> None:
    # YES bought at 0.30, resolves YES -> stake*(1/0.3 - 1).
    assert score_manifold.bet_pnl("YES", 25, 0.30, 1.0) == pytest.approx(25 * (1 / 0.3 - 1))
    # YES resolves NO -> total loss.
    assert score_manifold.bet_pnl("YES", 25, 0.30, 0.0) == pytest.approx(-25.0)
    # NO bought at 0.30, resolves NO -> profit.
    assert score_manifold.bet_pnl("NO", 25, 0.30, 0.0) == pytest.approx(
        25 * (1.0 / 0.7 - 1)
    )


def test_brier() -> None:
    assert score_manifold.brier(0.9, True) == pytest.approx(0.01)
    assert score_manifold.brier(0.9, False) == pytest.approx(0.81)


def _pair_records() -> list[ForecastRecord]:
    """A synthetic blind+sighted pair on one market: p_0=0.30, blind=0.85, sighted=0.90."""
    common = dict(question="Will X happen?", question_type="binary")
    blind = ForecastRecord(
        **common, probability=0.85, blind=True,
        crowd={"value": 0.30, "source": "manifold market", "shown_to_agent": False},
        source={"platform": "manifold", "question_id": "m1", "pair_id": "pair1",
                "mode": "blind"},
    )
    sighted = ForecastRecord(
        **common, probability=0.90, blind=False,
        crowd={"value": 0.30, "source": "manifold market", "shown_to_agent": True},
        source={"platform": "manifold", "question_id": "m1", "pair_id": "pair1",
                "mode": "sighted",
                "bet": {"outcome": "YES", "stake": 25, "dry_run": True,
                        "p_market_at_bet": 0.30}},
    )
    return [blind, sighted]


def test_score_rows_open_market_movement() -> None:
    records = _pair_records()
    # Market rose from 0.30 to 0.55 (toward both our high forecasts), still open.
    state = {"probability": 0.55, "resolved": False, "outcome": None}
    result = score_manifold.score_rows(records, lambda mid: state)
    assert result["summary"]["n_pairs"] == 1
    row = result["rows"][0]
    assert row["movement_blind"] == pytest.approx(0.25)
    assert row["movement_sighted"] == pytest.approx(0.25)
    # No resolution yet -> no Brier, bet marked to the open price.
    assert "brier_blind" not in row
    assert row["bet"]["pnl"] == pytest.approx(25 * (0.55 / 0.30 - 1))


def test_score_rows_resolved_market_brier_and_pnl() -> None:
    records = _pair_records()
    state = {"probability": 1.0, "resolved": True, "outcome": True}  # resolved YES
    result = score_manifold.score_rows(records, lambda mid: state)
    row = result["rows"][0]
    assert row["brier_blind"] == pytest.approx((0.85 - 1) ** 2)
    assert row["brier_sighted"] == pytest.approx((0.90 - 1) ** 2)
    # YES bet at 0.30, resolved YES -> marked to 1.0.
    assert row["bet"]["pnl"] == pytest.approx(25 * (1.0 / 0.30 - 1))
    s = result["summary"]
    assert s["n_resolved"] == 1 and s["n_brier_scored"] == 1
    assert s["brier_sighted"] == pytest.approx(0.01)


def test_render_table_smoke() -> None:
    result = score_manifold.score_rows(
        _pair_records(), lambda mid: {"probability": 0.55, "resolved": False, "outcome": None}
    )
    table = score_manifold.render_table(result)
    assert "blind-vs-sighted" in table
    assert "mean movement-toward-us" in table


# --------------------------------------------------------------------------- market_read gate


def test_market_read_validation_missing_and_invalid() -> None:
    # Missing -> a repairable error that lists the allowed values.
    missing = run_manifold.validate_market_read({"probability": 0.6})
    assert missing and "informed" in missing[0] and "herding" in missing[0]
    # An unknown value is equally repairable.
    assert run_manifold.validate_market_read({"market_read": "bogus"})
    # Each allowed value passes; case/whitespace is normalized.
    for value in run_manifold.MARKET_READS:
        assert run_manifold.validate_market_read({"market_read": value}) == []
    assert run_manifold.validate_market_read({"market_read": "  INFORMED "}) == []


def test_run_informed_read_still_bets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # [AMENDED 2026-07-11] market_read is no longer a bet gate: an "informed" read is
    # journaled as a preregistered hypothesis but the divergent bet still goes through.
    market = mk("inf", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90, market_read="informed"))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 5000.0)
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    seed_phase(tmp_path, phase=1)
    args = make_args(tmp_path, live=True)
    assert run_manifold.run(args) == 0

    assert len(spy.calls) == 1  # informed no longer gates: the divergent bet is placed
    assert spy.calls[0][2] == "YES"
    rows = read_journal(args.journal)
    sighted = next(r for r in rows if r["source"]["mode"] == "sighted")
    assert sighted["source"]["market_read"] == "informed"  # still REQUIRED + journaled
    assert sighted["source"]["bet"]["outcome"] == "YES"    # and the bet IS recorded
    assert "market_read=informed" in capsys.readouterr().out  # the informational marker


def test_run_herding_read_produces_bet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    market = mk("herd", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90, market_read="stale"))
    monkeypatch.setattr(run_manifold, "place_bet", BetSpy())

    args = make_args(tmp_path)  # fresh -> phase 0 dry-run; a would-be bet is still journaled
    assert run_manifold.run(args) == 0
    sighted = next(r for r in read_journal(args.journal) if r["source"]["mode"] == "sighted")
    assert sighted["source"]["market_read"] == "stale"
    assert sighted["source"]["bet"]["outcome"] == "YES"
    assert sighted["source"]["bet"]["dry_run"] is True


def test_run_sighted_missing_market_read_fails_the_pair(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    market = mk("nomr", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    # The agent never returns market_read -> the sighted repair loop exhausts and the pair
    # is dropped (neither mode journaled), exactly like any invalid-payload failure.
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90, market_read=None))
    monkeypatch.setattr(run_manifold, "place_bet", BetSpy())

    args = make_args(tmp_path)
    assert run_manifold.run(args) == 0
    # The pair is dropped before either mode is journaled (no file, or an empty one).
    assert not Path(args.journal).exists() or read_journal(args.journal) == []


# --------------------------------------------------------------------------- source floor


def test_run_source_floor_announced_and_journaled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The tier's min_sources floor (medium -> 3) is announced in every brief and the
    # consulted sources land in the journal on BOTH modes.
    market = mk("src", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    srcs = ["https://a.example", "https://b.example", "https://c.example"]
    agent = ScriptedAgent(0.90, sources=srcs)
    monkeypatch.setattr(run_bot, "run_agent", agent)
    monkeypatch.setattr(run_manifold, "place_bet", BetSpy())

    args = make_args(tmp_path)  # medium tier -> min_sources = 3
    assert run_manifold.run(args) == 0
    # Announced in the brief the blind AND sighted agents saw.
    assert agent.calls
    assert all("one with fewer sources is not used" in c["prompt"] for c in agent.calls)
    assert all("at least 3 DISTINCT" in c["prompt"] for c in agent.calls)
    # Journaled on both records.
    rows = read_journal(args.journal)
    assert len(rows) == 2
    for r in rows:
        assert r["research"]["sources"] == srcs
        assert r["research"]["n_searches"] == 3


def test_run_source_floor_rejects_too_few_sources(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # An agent returning fewer than the floor (here 0 < 3) is rejected by the repair loop;
    # the stub repeats the too-thin payload, so the pair is dropped entirely.
    market = mk("thin", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90, sources=[]))
    monkeypatch.setattr(run_manifold, "place_bet", BetSpy())

    args = make_args(tmp_path)  # medium -> min_sources = 3; [] fails the floor
    assert run_manifold.run(args) == 0
    assert not Path(args.journal).exists() or read_journal(args.journal) == []


# --------------------------------------------------------------------------- phase machine


def mf_record(
    pair_id: str, mode: str, p: float, p_market: float, *, market_id: str = "m",
    bet: dict[str, Any] | None = None, market_read: str | None = None,
    forecast_at: str | None = None, resolved: bool | None = None,
) -> ForecastRecord:
    """A synthetic manifold forecast record for the phase-machine tests."""
    src: dict[str, Any] = {
        "platform": "manifold", "question_id": market_id, "pair_id": pair_id, "mode": mode,
    }
    if market_read is not None:
        src["market_read"] = market_read
    if bet is not None:
        src["bet"] = bet
    rec = ForecastRecord(
        question="Will X happen?", question_type="binary", probability=p,
        blind=(mode == "blind"), forecast_at=forecast_at, source=src,
        crowd={"value": p_market, "source": "manifold market",
               "shown_to_agent": mode == "sighted"},
    )
    if resolved is not None:
        rec.status = "resolved"
        rec.resolution = {"outcome": resolved, "resolved_on": "2026-07-01", "note": ""}
    return rec


def test_fresh_run_creates_phase0_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    market = mk("f0", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "place_bet", BetSpy())

    args = make_args(tmp_path)
    assert not Path(args.phase_file).exists()
    assert run_manifold.run(args) == 0
    assert Path(args.phase_file).exists()
    state = json.loads(Path(args.phase_file).read_text(encoding="utf-8"))
    assert state["phase"] == 0 and state["killed"] is False


def test_phase0_forces_dry_run_even_with_live(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    market = mk("p0", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 5000.0)
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    args = make_args(tmp_path, live=True)  # fresh journal -> phase 0
    assert run_manifold.run(args) == 0
    assert spy.calls == []  # phase 0 forces dry-run regardless of --live
    sighted = next(r for r in read_journal(args.journal) if r["source"]["mode"] == "sighted")
    assert sighted["dry_run"] is True
    assert sighted["source"]["bet"]["dry_run"] is True  # would-be bet still journaled


def test_phase_promotion_0_to_1_journals_evidence() -> None:
    records: list[ForecastRecord] = []
    for i in range(3):
        pid = f"p{i}"
        records.append(mf_record(pid, "blind", 0.60, 0.40, market_id=f"m{i}"))
        records.append(mf_record(
            pid, "sighted", 0.62, 0.40, market_id=f"m{i}", market_read="herding",
            bet={"outcome": "YES", "stake": 25, "dry_run": True, "p_market_at_bet": 0.40},
        ))
    state = {"phase": 0, "killed": False, "history": []}
    new, transitions = run_manifold.evaluate_promotions(state, records, lambda mid: {})
    assert new["phase"] == 1 and new["killed"] is False
    assert transitions[0]["to"] == 1
    ev = transitions[0]["evidence"]
    assert ev["valid_pairs"] == 3 and ev["bet_decisions_evaluated"] == 3
    # The transition was appended to history with its evidence.
    assert new["history"][-1]["evidence"]["valid_pairs"] == 3


def test_phase_promotion_0_to_1_not_met_without_pairs() -> None:
    # Only 2 valid pairs -> stays at phase 0.
    records: list[ForecastRecord] = []
    for i in range(2):
        pid = f"p{i}"
        records.append(mf_record(pid, "blind", 0.60, 0.40, market_id=f"m{i}"))
        records.append(mf_record(pid, "sighted", 0.62, 0.40, market_id=f"m{i}",
                                 market_read="herding"))
    state = {"phase": 0, "killed": False, "history": []}
    new, transitions = run_manifold.evaluate_promotions(state, records, lambda mid: {})
    assert new["phase"] == 0 and transitions == []


def _movement_journal(
    n: int, n_toward: int, *, now: datetime, dry_run: bool = False
) -> tuple[list[ForecastRecord], dict[str, dict[str, Any]]]:
    """n live divergent YES bets (p_us=0.9, entry 0.4), `n_toward` of which the market moved
    toward; plus a lookup mapping each market to its current (open) price."""
    old = (now - timedelta(days=10)).isoformat(timespec="seconds")
    records: list[ForecastRecord] = []
    states: dict[str, dict[str, Any]] = {}
    for i in range(n):
        mid = f"bet{i}"
        p_now = 0.60 if i < n_toward else 0.30  # toward = price rose toward our 0.9
        states[mid] = {"probability": p_now, "resolved": False, "outcome": None}
        records.append(mf_record(
            f"b{i}", "sighted", 0.90, 0.40, market_id=mid, market_read="herding",
            forecast_at=old,
            bet={"outcome": "YES", "stake": 25, "dry_run": dry_run,
                 "p_market_at_bet": 0.40},
        ))
    return records, states


def test_phase_promotion_1_to_2(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 7, 11, tzinfo=UTC)
    records, states = _movement_journal(50, 40, now=now)  # 40/50 toward -> p << 0.05
    # 10 resolved pairs where sighted (0.9) beats blind (0.8) on YES resolutions.
    for i in range(10):
        pid, mid = f"rp{i}", f"res{i}"
        states[mid] = {"probability": 1.0, "resolved": True, "outcome": True}
        records.append(mf_record(pid, "blind", 0.80, 0.50, market_id=mid))
        records.append(mf_record(pid, "sighted", 0.90, 0.50, market_id=mid))

    state = {"phase": 1, "killed": False, "history": []}
    new, transitions = run_manifold.evaluate_promotions(
        state, records, lambda mid: states[mid], now=now
    )
    assert new["phase"] == 2 and new["killed"] is False
    ev = transitions[-1]["evidence"]
    assert ev["n_movement"] == 50 and ev["moved_toward"] == 40 and ev["moved_away"] == 10
    assert ev["binomial_p"] < 0.05
    assert ev["n_resolved_pairs"] == 10
    assert ev["brier_sighted"] <= ev["brier_blind"]


def test_phase_1_to_2_blocked_when_sighted_brier_worse() -> None:
    now = datetime(2026, 7, 11, tzinfo=UTC)
    records, states = _movement_journal(50, 40, now=now)
    # Sighted (0.6) LOSES to blind (0.9) on YES resolutions -> Brier gate fails.
    for i in range(10):
        pid, mid = f"rp{i}", f"res{i}"
        states[mid] = {"probability": 1.0, "resolved": True, "outcome": True}
        records.append(mf_record(pid, "blind", 0.90, 0.50, market_id=mid))
        records.append(mf_record(pid, "sighted", 0.60, 0.50, market_id=mid))
    state = {"phase": 1, "killed": False, "history": []}
    new, transitions = run_manifold.evaluate_promotions(
        state, records, lambda mid: states[mid], now=now
    )
    assert new["phase"] == 1 and transitions == []  # movement passes but Brier blocks


def test_phase_kill_path_sets_killed() -> None:
    now = datetime(2026, 7, 11, tzinfo=UTC)
    records, states = _movement_journal(50, 20, now=now)  # 20/50 toward -> rate 0.4 <= 0.5
    state = {"phase": 1, "killed": False, "history": []}
    new, transitions = run_manifold.evaluate_promotions(
        state, records, lambda mid: states[mid], now=now
    )
    assert new["killed"] is True
    assert transitions[-1]["to"] == "killed"
    assert transitions[-1]["evidence"]["n_movement"] == 50


def test_eval_phase1_excludes_dry_run_bets() -> None:
    # The movement test counts LIVE divergent bets only: an aged dry-run would-be bet is
    # excluded from n_movement while an otherwise-identical placed bet counts.
    now = datetime(2026, 7, 11, tzinfo=UTC)
    old = (now - timedelta(days=10)).isoformat(timespec="seconds")
    states = {mid: {"probability": 0.60, "resolved": False, "outcome": None}
              for mid in ("live", "paper")}
    records = [
        mf_record("a", "sighted", 0.90, 0.40, market_id="live", forecast_at=old,
                  bet={"outcome": "YES", "stake": 25, "dry_run": False,
                       "p_market_at_bet": 0.40}),
        mf_record("b", "sighted", 0.90, 0.40, market_id="paper", forecast_at=old,
                  bet={"outcome": "YES", "stake": 25, "dry_run": True,
                       "p_market_at_bet": 0.40}),
    ]
    ev = run_manifold.eval_phase1(records, lambda mid: states[mid], now=now)
    assert ev["n_movement"] == 1 and ev["moved_toward"] == 1


def test_phase_kill_ignores_dry_run_bets() -> None:
    # 50 aged divergent DRY-RUN bets at toward-rate 0.4 must NOT trip the permanent kill:
    # would-be bets carry no live-money movement evidence.
    now = datetime(2026, 7, 11, tzinfo=UTC)
    records, states = _movement_journal(50, 20, now=now, dry_run=True)
    state = {"phase": 1, "killed": False, "history": []}
    new, transitions = run_manifold.evaluate_promotions(
        state, records, lambda mid: states[mid], now=now
    )
    assert new["killed"] is False and transitions == []


def test_killed_state_blocks_betting_forever(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    market = mk("kk", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 5000.0)
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    seed_phase(tmp_path, phase=2, killed=True)  # killed persists across runs
    args = make_args(tmp_path, live=True)
    assert run_manifold.run(args) == 0
    assert spy.calls == []  # betting disabled permanently; forecasting continues


def test_binomial_p_value_hand_computed() -> None:
    assert run_manifold.binomial_p_value(35, 50) < 0.05      # ~0.0033
    assert run_manifold.binomial_p_value(26, 50) >= 0.05     # ~0.44
    assert run_manifold.binomial_p_value(50, 50) == pytest.approx(0.5 ** 50)
    assert run_manifold.binomial_p_value(0, 0) is None


# --------------------------------------------------------------------------- phase-2 sizing


def test_kelly_stake_cap_and_floor() -> None:
    # p=0.7, m=0.5, balance=2000 -> kelly=0.4; raw=0.25*0.4*2000=200; cap=5%*2000=100.
    assert run_manifold.kelly_stake(0.70, 0.50, 2000) == pytest.approx(100.0)
    # NO-side mirror: kelly=(m-p)/m=0.4 -> same 100.
    assert run_manifold.kelly_stake(0.30, 0.50, 2000) == pytest.approx(100.0)
    # Thin edge + small balance -> raw below 10 -> floored to 10.
    assert run_manifold.kelly_stake(0.58, 0.50, 200) == pytest.approx(10.0)


def test_convergence_exit_and_reforecast_detection() -> None:
    assert run_manifold.should_converge_exit(0.60, 0.58) is True   # within 0.03
    assert run_manifold.should_converge_exit(0.60, 0.50) is False
    # YES entry 0.40, price fell to 0.25 -> 0.15 against us (> 0.10) -> re-forecast.
    assert run_manifold.should_reforecast(0.90, 0.40, 0.25) is True
    assert run_manifold.should_reforecast(0.90, 0.40, 0.55) is False  # moved toward us


def test_open_exposure_counts_only_open_placed_bets() -> None:
    records = [
        mf_record("a", "sighted", 0.9, 0.4, market_id="ma",
                  bet={"outcome": "YES", "stake": 25, "dry_run": False}),      # counts
        mf_record("b", "sighted", 0.9, 0.4, market_id="mb",
                  bet={"outcome": "YES", "stake": 30, "dry_run": True}),       # dry-run: out
        mf_record("c", "sighted", 0.9, 0.4, market_id="mc", resolved=True,
                  bet={"outcome": "YES", "stake": 40, "dry_run": False}),      # resolved: out
        mf_record("d", "sighted", 0.9, 0.4, market_id="md"),                   # no bet: out
    ]
    assert run_manifold.open_exposure(records) == pytest.approx(25.0)


def test_open_exposure_live_state_lookup() -> None:
    # Journal status is never written back, so the live lookup is what closes a position:
    # a resolved market's stake falls out; a lookup failure fails CLOSED (still counted);
    # no lookup (offline/dry paths) keeps journal-only behavior.
    records = [
        mf_record("a", "sighted", 0.9, 0.4, market_id="open1",
                  bet={"outcome": "YES", "stake": 25, "dry_run": False}),
        mf_record("b", "sighted", 0.9, 0.4, market_id="done1",
                  bet={"outcome": "NO", "stake": 40, "dry_run": False}),
    ]
    states = {
        "open1": {"probability": 0.5, "resolved": False, "outcome": None},
        "done1": {"probability": 1.0, "resolved": True, "outcome": True},
    }
    live = run_manifold.open_exposure(records, state_lookup=lambda mid: states[mid])
    assert live == pytest.approx(25.0)

    def raising(mid: str) -> dict[str, Any]:
        raise RuntimeError("api down")

    assert run_manifold.open_exposure(records, state_lookup=raising) == pytest.approx(65.0)
    assert run_manifold.open_exposure(records) == pytest.approx(65.0)


def _positioned_record(qid: str = "held", stake: float = 100.0) -> ForecastRecord:
    """A sighted record carrying one placed, unexited Manifold position."""
    return ForecastRecord(
        question="held position", question_type="binary", probability=0.50, blind=False,
        source={"platform": "manifold", "question_id": qid, "pair_id": "p",
                "bet": {"outcome": "YES", "stake": stake, "dry_run": False,
                        "p_market_at_bet": 0.70}},
    )


def test_is_open_position_tracks_the_exit_stamp() -> None:
    placed = {"outcome": "YES", "stake": 25, "dry_run": False}
    assert run_manifold.is_open_position(placed)
    assert not run_manifold.is_open_position(None)
    assert not run_manifold.is_open_position({**placed, "dry_run": True})
    # Once the sweep stamps an exit the position is closed for every reader.
    assert not run_manifold.is_open_position({**placed, "exit": {"reason": "convergence"}})


def test_record_position_exit_persists_and_releases_exposure(tmp_path: Path) -> None:
    journal = Journal(str(tmp_path / "manifold.jsonl"))
    record = _positioned_record()
    journal.append(record)
    before = journal.all()
    assert run_manifold.open_exposure(before) == 100.0
    assert run_manifold.already_bet_market_ids(journal) == {"held"}

    stamped = journal.all()[0]
    in_memory_bet = stamped.source["bet"]
    assert run_manifold.record_position_exit(
        journal, stamped.id, "convergence", 0.52, bet=in_memory_bet
    )
    # Persisted...
    reread = journal.all()[0].source["bet"]["exit"]
    assert reread["reason"] == "convergence" and reread["price"] == 0.52
    # ...and the caller's snapshot is stamped too, so the exposure computed later in the SAME
    # run off that pre-read list already excludes the freed stake.
    assert in_memory_bet["exit"]["reason"] == "convergence"
    assert run_manifold.open_exposure([stamped]) == 0.0
    # The open-position guard releases as well, so the market can be re-entered.
    assert run_manifold.already_bet_market_ids(journal) == set()


def test_missing_position_error_only_matches_client_side_no_shares() -> None:
    def http(code: int, body: str) -> urllib.error.HTTPError:
        return urllib.error.HTTPError(
            "https://api.manifold.markets/v0/market/x/sell", code, "Forbidden", {},
            io.BytesIO(body.encode("utf-8")),
        )

    assert run_manifold.is_missing_position_error(
        http(403, '{"message":"You don\'t have any shares to sell."}')
    )
    assert run_manifold.is_missing_position_error(http(400, '{"message":"No position found"}'))
    # A real auth/endpoint failure must stay a loud error, never be written off as closed.
    assert not run_manifold.is_missing_position_error(http(403, '{"message":"Unauthorized"}'))
    # 5xx: Manifold is unwell and the position may still be open -> retry, never write off.
    assert not run_manifold.is_missing_position_error(
        http(503, '{"message":"You do not have any shares"}')
    )
    assert not run_manifold.is_missing_position_error(RuntimeError("no shares"))


def test_no_price_band_prescreen() -> None:
    # [REMOVED 2026-08-20] Near-certain markets are no longer excluded from selection by
    # price; the EV entry gate judges them on return per mana instead. This test pins the
    # removal so the band cannot creep back in silently.
    assert len(run_manifold.select_markets([mk(probability=0.01)], 10, NOW_MS)) == 1
    assert len(run_manifold.select_markets([mk(probability=0.99)], 10, NOW_MS)) == 1
    no_prob = mk()
    del no_prob["probability"]
    assert len(run_manifold.select_markets([no_prob], 10, NOW_MS)) == 1


def test_live_selection_excludes_markets_already_held(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A held market's forecast cannot become a bet (the position guard rejects it later),
    # so on the live path it must be excluded BEFORE the paid forecast, not after.
    captured: dict[str, Any] = {}

    def spy_gather(limit: int, **kw: Any) -> list[dict[str, Any]]:
        captured["exclude"] = kw.get("exclude")
        return []

    monkeypatch.setattr(run_manifold, "gather_markets", spy_gather)
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 2000.0)
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")
    for name in run_manifold.METERED_AUTH_ENV:  # a dev shell's gateway vars must not trip
        monkeypatch.delenv(name, raising=False)  # the subscription-auth guard
    journal = Journal(str(tmp_path / "manifold.jsonl"))
    journal.append(_positioned_record(qid="held", stake=50))
    seed_phase(tmp_path, phase=1)
    assert run_manifold.run(make_args(tmp_path, live=True)) == 0
    assert "held" in captured["exclude"]


def _seed_for_headroom(balance: float, headroom: float) -> float:
    """Open stake leaving exactly ``headroom`` under the equity-based exposure cap.

    The cap is a fraction F of EQUITY (cash + open stake), not of cash, so the headroom a
    given seed leaves is F*(balance + E) - E. Inverting keeps these tests derived from the
    constants rather than from a hand-computed number, which is what lets EXPOSURE_CAP_FRAC
    be retuned without editing them.
    """
    f = run_manifold.EXPOSURE_CAP_FRAC
    return (f * balance - headroom) / (1.0 - f)


def test_no_headroom_skips_new_market_spend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Exposure at the cap: every new-market forecast would be discarded by the in-loop cap,
    # so none may be bought. gather_markets must not even run (no listing fetch, no spend).
    def boom(limit: int, **kw: Any) -> list[dict[str, Any]]:
        raise AssertionError("gather_markets must not be called with zero bet headroom")

    monkeypatch.setattr(run_manifold, "gather_markets", boom)
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 1200.0)
    monkeypatch.setattr(
        score_manifold, "fetch_market_state", lambda mid: dict(OPEN_STATE)
    )
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")
    for name in run_manifold.METERED_AUTH_ENV:  # a dev shell's gateway vars must not trip
        monkeypatch.delenv(name, raising=False)  # the subscription-auth guard
    journal = Journal(str(tmp_path / "manifold.jsonl"))
    # headroom 1 mana < the stake floor, so no new-market forecast could ever be bought
    journal.append(_positioned_record(qid="big", stake=_seed_for_headroom(1200.0, 1.0)))
    seed_phase(tmp_path, phase=1)
    assert run_manifold.run(make_args(tmp_path, live=True)) == 0


def test_exposure_cap_blocks_a_bet_over_30pct(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    market = mk("e", probability=0.30, groupSlugs=["x"])
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 1200.0)
    monkeypatch.setattr(score_manifold, "fetch_market_state", lambda mid: dict(OPEN_STATE))
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    # Pre-seed open exposure just under the cap on a different market, leaving headroom
    # above the stake floor (so the pre-spend gate still selects markets) but below the
    # 25-mana stake: the in-loop cap must block the bet. Derived from the constants so
    # tuning EXPOSURE_CAP_FRAC does not need a test edit.
    seed = _seed_for_headroom(1200.0, run_manifold.KELLY_STAKE_FLOOR)
    journal = Journal(str(tmp_path / "manifold.jsonl"))
    journal.append(ForecastRecord(
        question="prior open bet", question_type="binary", probability=0.9,
        source={"platform": "manifold", "question_id": "other", "pair_id": "old",
                "bet": {"outcome": "YES", "stake": seed, "dry_run": False}},
    ))
    seed_phase(tmp_path, phase=1)
    args = make_args(tmp_path, live=True)
    assert run_manifold.run(args) == 0
    assert spy.calls == []  # the exposure cap refused the bet


# ------------------------------------------------------------------ transient GET retry


class TestTransientGetRetry:
    """A 503 on an idempotent read must cost a moment, not an hourly cycle."""

    @pytest.fixture(autouse=True)
    def _no_real_sleeping(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(run_manifold.time, "sleep", lambda _s: None)

    @staticmethod
    def _http_error(code: int) -> urllib.error.HTTPError:
        return urllib.error.HTTPError("http://x", code, "boom", {}, None)  # type: ignore[arg-type]

    def test_retries_a_503_and_then_succeeds(self) -> None:
        calls = []

        def flaky() -> str:
            calls.append(1)
            if len(calls) < 3:
                raise self._http_error(503)
            return "ok"

        assert run_manifold._get_json(flaky, "balance read") == "ok"
        assert len(calls) == 3

    @pytest.mark.parametrize("code", [429, 500, 502, 503, 504])
    def test_every_transient_code_is_retried(self, code: int) -> None:
        calls = []

        def flaky() -> str:
            calls.append(1)
            if len(calls) < 2:
                raise self._http_error(code)
            return "ok"

        assert run_manifold._get_json(flaky, "read") == "ok"
        assert len(calls) == 2

    @pytest.mark.parametrize("code", [400, 401, 403, 404])
    def test_permanent_errors_raise_immediately(self, code: int) -> None:
        # A 4xx says the request is wrong; repeating it wastes the run's deadline and would
        # hammer the API on, say, a revoked key.
        calls = []

        def broken() -> str:
            calls.append(1)
            raise self._http_error(code)

        with pytest.raises(urllib.error.HTTPError):
            run_manifold._get_json(broken, "read")
        assert len(calls) == 1

    def test_network_errors_are_retried(self) -> None:
        calls = []

        def flaky() -> str:
            calls.append(1)
            if len(calls) < 2:
                raise urllib.error.URLError("connection reset")
            return "ok"

        assert run_manifold._get_json(flaky, "read") == "ok"

    def test_gives_up_after_the_attempt_budget(self) -> None:
        calls = []

        def always_503() -> str:
            calls.append(1)
            raise self._http_error(503)

        with pytest.raises(urllib.error.HTTPError):
            run_manifold._get_json(always_503, "read")
        assert len(calls) == run_manifold.GET_ATTEMPTS

    def test_a_transient_balance_blip_no_longer_disables_betting(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # The live 2026-08-22T18:17Z failure, end to end: one 503 then a good response.
        opened = []

        class _Resp:
            def read(self) -> bytes:
                return b'{"balance": 1944}'

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *a: object) -> None:
                return None

        def urlopen(request: Any, timeout: int = 30) -> Any:
            opened.append(request)
            if len(opened) == 1:
                raise self._http_error(503)
            return _Resp()

        monkeypatch.setattr(run_manifold.urllib.request, "urlopen", urlopen)
        assert run_manifold.get_balance("k") == pytest.approx(1944.0)
        assert len(opened) == 2
        assert "retrying" in capsys.readouterr().out


def test_order_posts_are_never_retried() -> None:
    # The safety property that scopes this change: a retried POST could place the order twice.
    # place_bet and sell must not route through _get_json.
    src = Path(run_manifold.__file__).read_text()
    for fn in ("def place_bet(", "def sell_position("):
        if fn not in src:
            continue
        body = src.split(fn, 1)[1].split("\ndef ", 1)[0]
        assert "_get_json" not in body, f"{fn} must not retry: POSTs are not idempotent"


# ------------------------------------------------------------------ capital allocation


def _seed_for_cluster_cap(balance: float) -> float:
    """Open stake in one theme that exactly fills that theme's cap.

    Self-referential, because the seed is itself part of the equity the cap is measured
    against: held = F*(balance + held)  =>  held = F*balance / (1 - F).
    """
    f = run_manifold.CLUSTER_CAP_FRAC
    return f * balance / (1.0 - f)


def _tagged_record(qid: str, stake: float, tag: str) -> ForecastRecord:
    return ForecastRecord(
        question=f"held {qid}", question_type="binary", probability=0.9,
        source={"platform": "manifold", "question_id": qid, "pair_id": f"p-{qid}",
                "bet": {"outcome": "YES", "stake": stake, "dry_run": False, "tag": tag}},
    )


class TestEquityDenominator:
    """The cap binds against cash + open stake, not against cash alone."""

    def test_equity_adds_open_stake_to_cash(self) -> None:
        assert run_manifold.equity(1200.0, 800.0) == 2000.0

    def test_cap_does_not_tighten_as_the_book_fills(self) -> None:
        # The bug this replaced: against CASH, deploying mana shrinks the cap that governs
        # the next bet, so the book ratchets toward paralysis. Against equity the ceiling is
        # a stable target weight — moving mana from cash into stake leaves it unchanged.
        f = run_manifold.EXPOSURE_CAP_FRAC
        start_cash, moved = 2000.0, 600.0
        empty = f * run_manifold.equity(start_cash, 0.0)
        filled = f * run_manifold.equity(start_cash - moved, moved)
        assert empty == pytest.approx(filled)
        # ...whereas the old cash-only rule would have fallen by the amount deployed.
        assert f * (start_cash - moved) < empty


class TestClusterExposure:
    def test_sums_only_the_matching_tag(self, tmp_path: Path) -> None:
        records = [_tagged_record("a", 100.0, "ai"), _tagged_record("b", 50.0, "ai"),
                   _tagged_record("c", 70.0, "politics")]
        assert run_manifold.cluster_exposure(records, "ai") == pytest.approx(150.0)
        assert run_manifold.cluster_exposure(records, "politics") == pytest.approx(70.0)
        assert run_manifold.cluster_exposure(records, "sports") == 0.0

    def test_untagged_positions_join_no_cluster(self, tmp_path: Path) -> None:
        records = [_positioned_record(qid="u", stake=500.0)]  # no tag stamped
        assert run_manifold.cluster_exposure(records, "ai") == 0.0
        assert run_manifold.cluster_exposure(records, "") == 0.0

    def test_resolved_positions_drop_out(self) -> None:
        records = [_tagged_record("a", 100.0, "ai"), _tagged_record("b", 50.0, "ai")]
        assert run_manifold.cluster_exposure(
            records, "ai", state_lookup=lambda qid: {"resolved": qid == "b"},
        ) == pytest.approx(100.0)

    def test_unreadable_market_stays_counted(self) -> None:
        # Fail closed, exactly as open_exposure does: an API blip must not uncap a theme.
        def boom(qid: str) -> dict[str, Any]:
            raise RuntimeError("market unreadable")

        records = [_tagged_record("a", 100.0, "ai")]
        assert run_manifold.cluster_exposure(
            records, "ai", state_lookup=boom
        ) == pytest.approx(100.0)


def test_cluster_cap_blocks_a_correlated_bet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The motivating case: three near-duplicate GPT-6 questions held 3.1x the per-bet cap
    # because nothing totalled a theme across runs. A fourth may not be added.
    market = mk("gpt6d", probability=0.30, groupSlugs=["ai"])
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 1200.0)
    monkeypatch.setattr(score_manifold, "fetch_market_state", lambda mid: dict(OPEN_STATE))
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    # One theme already at its cap, while GLOBAL headroom is plentiful — so only the cluster
    # cap can be what refuses this bet.
    journal = Journal(str(tmp_path / "manifold.jsonl"))
    held = _seed_for_cluster_cap(1200.0)
    journal.append(_tagged_record("gpt6a", held, "ai"))
    seed_phase(tmp_path, phase=1)
    assert run_manifold.run(make_args(tmp_path, live=True)) == 0
    assert spy.calls == []
    assert "cluster cap" in capsys.readouterr().out


def test_a_different_theme_still_trades(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The cap must bite per theme, not globally: an unrelated market is still tradable while
    # one theme sits full. Otherwise this is just the old blunt cap wearing a new name.
    market = mk("weather", probability=0.30, groupSlugs=["climate"])
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 1200.0)
    monkeypatch.setattr(score_manifold, "fetch_market_state", lambda mid: dict(OPEN_STATE))
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    journal = Journal(str(tmp_path / "manifold.jsonl"))
    held = _seed_for_cluster_cap(1200.0)
    journal.append(_tagged_record("gpt6a", held, "ai"))
    seed_phase(tmp_path, phase=1)
    assert run_manifold.run(make_args(tmp_path, live=True)) == 0
    assert spy.calls, "a market in an unfilled theme must still trade"


def test_bet_tag_reaches_the_journal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # build_record rebuilds source["bet"] from an allowlist, so an unnamed key is dropped
    # silently — which is exactly how `fill` was lost. Without the tag every future run
    # computes zero cluster exposure and the cap never binds.
    market = mk("tagged", probability=0.30, groupSlugs=["ai", "tech"])
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 1200.0)
    monkeypatch.setattr(score_manifold, "fetch_market_state", lambda mid: dict(OPEN_STATE))
    monkeypatch.setattr(run_manifold, "place_bet", BetSpy())
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")
    seed_phase(tmp_path, phase=1)
    assert run_manifold.run(make_args(tmp_path, live=True)) == 0

    records = Journal(str(tmp_path / "manifold.jsonl")).all()
    bets = [r.source["bet"] for r in records if (r.source or {}).get("bet")]
    assert bets, "expected a journaled bet"
    assert bets[-1].get("tag") == "ai"  # groupSlugs[0], matching top_tag


# ------------------------------------------------------------------ degradation markers


def test_betting_disabled_marker_on_balance_read_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A --live phase-1 run silently degraded to forecast-only must print the grep-able
    # marker (the workflow alert step watches stdout for BETTING-DISABLED).
    market = mk("bal", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))

    def bad_balance(key: str) -> float:
        raise RuntimeError("503 from /v0/me")

    monkeypatch.setattr(run_manifold, "get_balance", bad_balance)
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    seed_phase(tmp_path, phase=1)
    assert run_manifold.run(make_args(tmp_path, live=True)) == 0
    assert "BETTING-DISABLED: balance-read" in capsys.readouterr().out
    assert spy.calls == []


def test_betting_disabled_marker_on_missing_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    market = mk("nk", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "place_bet", BetSpy())
    # Stub the whole lookup: the env var AND the operator keyfile fallback must both miss.
    monkeypatch.setattr(run_manifold, "manifold_api_key", lambda: "")

    seed_phase(tmp_path, phase=1)
    assert run_manifold.run(make_args(tmp_path, live=True)) == 0
    assert "BETTING-DISABLED: no-key" in capsys.readouterr().out


def test_betting_disabled_marker_below_floor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    market = mk("bf", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "get_balance", lambda key: 500.0)  # < 1,100 floor
    spy = BetSpy()
    monkeypatch.setattr(run_manifold, "place_bet", spy)
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    seed_phase(tmp_path, phase=1)
    assert run_manifold.run(make_args(tmp_path, live=True)) == 0
    assert "BETTING-DISABLED: below-floor" in capsys.readouterr().out
    assert spy.calls == []


def test_no_marker_on_phase0_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Phase 0 forcing dry-run is a LEGITIMATE zero-bet state, not a degradation: no marker.
    market = mk("p0m", probability=0.30)
    monkeypatch.setattr(run_manifold, "gather_markets", lambda limit, **k: [market])
    monkeypatch.setattr(run_bot, "run_agent", ScriptedAgent(0.90))
    monkeypatch.setattr(run_manifold, "place_bet", BetSpy())
    monkeypatch.setenv("MANIFOLD_API_KEY", "test-key")

    assert run_manifold.run(make_args(tmp_path, live=True)) == 0  # fresh -> phase 0
    assert "BETTING-DISABLED" not in capsys.readouterr().out


def test_phase_load_save_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "phase.json"
    assert run_manifold.load_phase(path) == {"phase": 0, "killed": False, "history": []}
    state = {"phase": 2, "killed": False, "history": [{"to": 1, "at": "t", "evidence": {}}]}
    run_manifold.save_phase(path, state)
    assert run_manifold.load_phase(path) == state
