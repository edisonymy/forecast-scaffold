"""A future group window can already be present in the initial listing."""

import pytest
import run_bot


@pytest.mark.parametrize("later_status,covered,expected", [
    ("upcoming", False, [1, 2, 3]),
    ("open", True, [1, 2, 3]),
    ("open", False, [1, 2]),
])
def test_only_a_newly_forecastable_window_interrupts_refreshes(
    monkeypatch, tmp_path, later_status, covered, expected,
):
    class Client(run_bot.MetaculusClient):
        reads = 0

        def open_posts(self, tournament, *, limit):
            self.reads += 1
            sibling = {"id": 4, "type": "binary", "status": "upcoming",
                       "scheduled_close_time": "2090-01-01T00:00:00Z"}
            if self.reads > 1:
                sibling["status"] = later_status
                if covered:
                    sibling["my_forecasts"] = {"latest": {"start_time": 1}}
            return [{"id": 10, "group_of_questions": {"questions": [
                {"id": 1, "status": "open", "type": "binary"},
                {"id": 2, "type": "binary"},  # absent status still defaults to open
                {"id": 3, "status": "open", "type": "binary",
                 "my_forecasts": {"latest": {"start_time": 1}}},
                sibling,
            ]}}]

    forecasted = []

    def forecast(client, post, question, *args):
        forecasted.append(question["id"])
        return True

    monkeypatch.setattr(run_bot, "MetaculusClient", Client)
    monkeypatch.setattr(run_bot, "forecast_question", forecast)
    monkeypatch.setattr(run_bot, "MIDTICK_POLL_S", 0)
    argv = ["--tournament", "t", "--no-discover", "--refresh-hours", "48",
            "--dry-run", "--journal", str(tmp_path / "forecast.jsonl")]
    assert run_bot.main(argv) == 0
    assert forecasted == expected
