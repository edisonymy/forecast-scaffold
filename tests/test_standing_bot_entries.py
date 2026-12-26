"""The standing report covers every tournament bot.yml enters, not just name matches."""

from bench import standing


def test_bot_entries_reads_the_workflow():
    entries = standing.bot_entries()
    assert "33016" in entries  # Animal Futures: no slug, name outside BOT_TOURNAMENT_RE
    assert all(e and "," not in e for e in entries)


def test_entered_tournaments_are_reported_and_missing_ones_quiet(monkeypatch, tmp_path, capsys):
    wf = tmp_path / "bot.yml"
    wf.write_text("env:\n  EXTRA_TOURNAMENTS: market-pulse-27q1,33016\n", encoding="utf-8")
    monkeypatch.setattr(standing, "BOT_WORKFLOW", wf)

    class Client(standing.MetaculusClient):
        def __init__(self):
            super().__init__(token="offline")

        def tournaments(self):
            return []

        def _request(self, method, path, params=None):
            if path == "/users/me/":
                return {"username": "bot"}
            if path == "/projects/tournaments/market-pulse-27q1/":
                raise standing.MetaculusError("404")
            if path == "/projects/tournaments/33016/":
                return {"id": 33016, "name": "Animal Futures", "slug": None}
            if path == "/leaderboards/project/33016/":
                return []
            assert path == "/posts/"
            return {"results": []}

    monkeypatch.setattr(standing, "MetaculusClient", Client)
    assert standing.main(["--overlay", str(tmp_path / "o")]) == 0
    out = capsys.readouterr().out
    assert "1 tournament(s): 33016" in out
    assert "not found" not in out
