"""Update intervals per tournament (--refresh-hours-for) and questions left standing."""

import time
from datetime import UTC, datetime, timedelta

import pytest
import run_bot


@pytest.mark.parametrize("age,extra,expected", [
    (72, (), [1, 2, 3, 4]),
    (72, ("--refresh-hours-for", "33016=168"), [1, 2]),  # 2 is in both tournaments
    (169, ("--refresh-hours-for", "33016=168"), [1, 2, 3, 4]),
    (169, ("--refresh-hours-for", "33016=168", "--no-refresh", "4"), [1, 2, 3]),
    (30, ("--refresh-hours-for", "33016=24"), [2, 3, 4]),
    (72, ("--refresh-hours-for", "", "--no-refresh", ""), [1, 2, 3, 4]),
])
def test_schedule(monkeypatch, tmp_path, age, extra, expected):
    start = (datetime.now(UTC) - timedelta(hours=age)).timestamp()

    def post(qid, standing=True):
        question = {"id": qid, "type": "binary", "status": "open"}
        if standing:
            question["my_forecasts"] = {"latest": {"start_time": start}}
        return {"id": qid + 100, "question": question}

    listing = {"season": [post(1), post(2)], "33016": [post(2), post(3), post(4)]}
    forecasted = []

    class Client(run_bot.MetaculusClient):
        def open_posts(self, tournament, *, limit):
            return listing[tournament]

    monkeypatch.setattr(run_bot, "MetaculusClient", Client)
    monkeypatch.setattr(run_bot, "forecast_question",
                        lambda _c, _p, question, *_: forecasted.append(question["id"]) or True)
    argv = ["--tournament", "season,33016", "--no-discover", "--refresh-hours", "48",
            "--dry-run", "--journal", str(tmp_path / "j.jsonl"), *extra]
    assert run_bot.main(argv) == 0
    assert forecasted == expected

    # A question never forecast is always forecast, whatever the schedule says.
    forecasted.clear()
    listing["33016"] = [post(4, standing=False)]
    listing["season"] = []
    assert run_bot.main(argv) == 0
    assert forecasted == [4]


def test_refresh_an_expiring_choice_missing_a_current_option(monkeypatch, tmp_path):
    now = time.time()
    grace = now + 300
    labels = ["A", "B", "Other"]
    old = dict(start_time=now - 3600, end_time=grace, forecast_values=[0.6, None, 0.4])
    ready = dict(start_time=grace, end_time=None, forecast_values=[0.6, 0.3, 0.1])
    posts = []
    for i, latest in enumerate([old, ready, old, old], 1):
        options = ["A", "Other"] if i == 3 else labels
        q = dict(id=i, type="multiple_choice", options=options, all_options_ever=labels,
                 my_forecasts={"latest": latest})
        posts.append({"id": i + 10, "question": q})
    calls = []
    monkeypatch.setattr(run_bot.MetaculusClient, "open_posts", lambda *a, **k: posts)
    monkeypatch.setattr(run_bot, "forecast_question",
                        lambda _c, _p, q, *_: calls.append(q["id"]) or True)
    assert run_bot.main(["--dry-run", "--no-discover", "--tournament", "t",
                         "--refresh-hours", "48", "--no-refresh", "4",
                         "--journal", str(tmp_path / "j")]) == 0
    assert calls == [1]


@pytest.mark.parametrize("bad", ["33016", "33016=", "33016=0", "33016=-5", "=5", "33016=x"])
def test_a_malformed_interval_is_refused(bad):
    with pytest.raises(SystemExit):
        run_bot.main(["--tournament", "t", "--dry-run", "--refresh-hours-for", bad])


@pytest.mark.parametrize("latest,standing", [
    (None, False),
    ({"start_time": 1.0, "end_time": None}, True),
    ({"start_time": 1.0}, True),
    ({"start_time": 1.0, "end_time": 2.0}, False),  # withdrawn: must be forecast again
    ({"start_time": 1.0, "end_time": time.time() + 9e6}, True),
])
def test_a_withdrawn_forecast_is_not_a_standing_one(latest, standing):
    question = {"my_forecasts": {"latest": latest}}
    assert run_bot.MetaculusClient.already_forecasted(question) is standing
