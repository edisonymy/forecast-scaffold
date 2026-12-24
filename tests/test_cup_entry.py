"""Entering the next Metaculus Cup before Metaculus has created it (--cup-from)."""

from datetime import UTC, datetime, timedelta

import pytest
import run_bot

FALL = {"slug": "metaculus-cup-fall-2026", "name": "Metaculus Cup Fall 2026",
        "start_date": "2026-08-28T00:00:00Z", "forecasting_end_date": "2027-01-01T00:00:00Z"}
SPRING = {"slug": "cup-27", "name": "Metaculus Cup Spring 2027",
          "start_date": "2026-12-30T17:00:00Z", "forecasting_end_date": "2027-05-01T00:00:00Z"}
SUMMER = {"slug": "metaculus-cup-summer-2027", "name": "Metaculus Cup Summer 2027",
          "start_date": "2027-04-28T00:00:00Z", "forecasting_end_date": "2027-09-02T00:00:00Z"}
UNDATED = {"slug": "metaculus-cup", "name": "Metaculus Cup",
           "forecasting_end_date": "2027-12-31T00:00:00Z"}
FROM = datetime(2026, 12, 23, tzinfo=UTC)


@pytest.mark.parametrize("now,expected", [
    ("2026-12-24", []),          # only the fall edition is open
    ("2026-12-31", ["cup-27"]),  # both are open: the new one alone
    ("2027-04-29", ["cup-27"]),  # the summer edition has started too
    ("2027-05-02", []),
])
def test_only_the_next_edition_is_entered(now, expected):
    at = datetime.fromisoformat(now).replace(tzinfo=UTC)
    assert run_bot.discover_cup_slugs([FALL, SPRING, SUMMER, UNDATED], at, FROM) == expected


def run(monkeypatch, tmp_path, *extra, age_hours):
    now = datetime.now(UTC)
    cup = {"slug": "cup-27", "name": "Metaculus Cup Spring 2027",
           "start_date": (now - timedelta(days=1)).isoformat(),
           "forecasting_end_date": (now + timedelta(days=90)).isoformat()}
    held = {"my_forecasts": {"latest": {
        "start_time": (now - timedelta(hours=age_hours)).timestamp()}}}

    def post(pid, **question):
        return {"id": pid, "question": {"id": pid, "type": "binary", "status": "open",
                                        **question}}

    listing = {"season": [post(1, **held), post(2, **held)],
               "cup-27": [post(2, **held), post(3, **held), post(4)]}
    forecasted = []

    class Client(run_bot.MetaculusClient):
        def tournaments(self, *, limit=300):
            return [cup]

        def open_posts(self, tournament, *, limit):
            return listing[tournament]

    monkeypatch.setattr(run_bot, "MetaculusClient", Client)
    monkeypatch.setattr(run_bot, "forecast_question",
                        lambda _c, _p, question, *_: forecasted.append(question["id"]) or True)
    assert run_bot.main(["--tournament", "season", "--refresh-hours", "48", "--dry-run",
                         "--journal", str(tmp_path / "j.jsonl"), *extra]) == 0
    return forecasted


CUP = ("--cup-from", (datetime.now(UTC) - timedelta(days=5)).date().isoformat())


def test_cup_questions_are_updated_weekly_and_cross_listed_ones_as_usual(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, *CUP, age_hours=72) == [4, 1, 2]
    assert run(monkeypatch, tmp_path, *CUP, age_hours=169) == [4, 1, 2, 3]


def test_no_cup_without_the_flag_or_on_paid_openrouter(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, age_hours=169) == [1, 2]
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    reads = iter([0.0, 1.0, 1.0])  # before the run, then twice the same: settled
    monkeypatch.setattr(run_bot, "openrouter_spend_usd", lambda: next(reads))
    monkeypatch.setattr(run_bot.time, "sleep", lambda s: None)
    assert run(monkeypatch, tmp_path, *CUP, "--provider", "openrouter", "--budget", "5",
               age_hours=169) == [1, 2]
