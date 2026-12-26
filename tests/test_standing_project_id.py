"""The numeric selector used by the bot must also work in the read-only report."""

from bench import standing


def test_manual_id_for_project_with_no_slug(monkeypatch, tmp_path, capsys):
    class Client(standing.MetaculusClient):
        def __init__(self):
            super().__init__(token="offline")

        def tournaments(self):
            return []

        def _request(self, method, path, params=None):
            assert method == "GET"
            if path == "/users/me/":
                return {"username": "bot"}
            if path == "/projects/tournaments/33016/":
                return {"id": 33016, "name": "Animal Futures", "slug": None}
            if path == "/leaderboards/project/33016/":
                return []
            assert path == "/posts/" and ("tournaments", "33016") in params
            return {"results": [{"question": {"id": 1, "status": "open"}}]}

    monkeypatch.setattr(standing, "MetaculusClient", Client)
    monkeypatch.setattr(standing, "bot_entries", lambda: [])
    assert standing.main(["--slugs", "33016,33016", "--overlay", str(tmp_path / "o")]) == 0
    output = capsys.readouterr().out
    assert "1 tournament(s): 33016" in output
    assert "=== 33016" in output and "questions 1" in output
    assert "None" not in output


def test_existing_slug_takes_precedence():
    assert standing.project_key({"id": 33131, "slug": "market-pulse-26q4"}) == "market-pulse-26q4"
