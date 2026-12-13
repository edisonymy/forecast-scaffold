"""Coverage must survive the gap between submission and resolution sync."""

from bench import standing


def test_account_forecasts_on_later_pages_and_group_members_count_before_sync():
    class Client:
        def _request(self, method, path, params):
            assert (method, path) == ("GET", "/posts/")
            assert ("tournaments", "season") in params
            # The posts serializer only populates the user's own forecasts with CP enabled.
            mine = {"my_forecasts": {"latest": {"start_time": 1}}} if (
                ("with_cp", "true") in params
            ) else {}
            if ("offset", 0) in params:
                return {"results": [{"question": {"id": 1, "status": "closed", **mine}}],
                        "next": "next page"}
            assert ("offset", 1) in params
            return {"results": [{"group_of_questions": {"questions": [
                {"id": 2, "status": "resolved", **mine},
                {"id": 3, "status": "closed", "my_forecasts": {"latest": None}},
                {"id": 4, "status": "upcoming"},
            ]}}]}

    questions = standing.tournament_questions(Client(), "season")
    split = standing.own_split(questions, {})
    assert split["questions"] == 4
    assert split["missed"] == 1
    assert split["by_type"] == {}
