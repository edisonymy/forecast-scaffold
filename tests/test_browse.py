"""The page reader's own logic. That a browser really starts in the box is code_tools --selftest."""

import sys
from types import SimpleNamespace

import pytest

from bot import run_bot

sys.path.insert(0, str(run_bot.SKILL / "scripts"))
import browse  # noqa: E402

SEEN = {"url": "https://x.org/", "status": 200, "title": "T", "notes": [],
        "text": "\n".join(f"line {i}" for i in range(100)), "files": []}


def test_it_prints_the_text_and_says_what_it_left_out():
    whole = browse.report(SEEN, None, 10_000)
    assert "line 0\n" in whole and whole.endswith("line 99") and "[cut" not in whole
    assert "[cut at 50 of" in browse.report(SEEN, None, 50)


def test_find_prints_the_lines_around_a_match():
    found = browse.report(SEEN, "LINE 50", 10_000)
    assert "line 46\n" in found and "line 54" in found
    assert "line 45" not in found and "line 55" not in found
    assert "is not on the page" in browse.report(SEEN, "absent", 10_000)


def test_a_refusal_is_named_and_data_files_are_listed_largest_first():
    text = browse.report({**SEEN, "status": 403, "files": [
        ("https://x.org/a", 300, "a.json"), ("https://x.org/b", 900, "b.csv")]}, None, 100)
    assert "refused" in text and text.index("b.csv") < text.index("a.json")


def test_the_proxy_login_is_passed_apart_from_its_address(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://me:word@localhost:3128")
    assert browse.proxy() == {
        "server": "http://localhost:3128", "username": "me", "password": "word"}
    monkeypatch.delenv("HTTPS_PROXY")
    monkeypatch.delenv("https_proxy", raising=False)
    assert browse.proxy() is None


def test_it_falls_back_to_chrome_and_then_says_why_neither_started():
    def start(works):
        def launch(channel=None, **_):
            if channel not in works:
                raise OSError(f"no {channel}\nlong log")
            return channel
        return SimpleNamespace(chromium=SimpleNamespace(launch=launch))

    assert browse.launch(start([None])) is None
    assert browse.launch(start(["chrome"])) == "chrome"
    with pytest.raises(RuntimeError, match="no None; Chrome: no chrome$"):
        browse.launch(start([]))


def test_without_a_browser_it_says_so(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    assert browse.main(["https://x.org/"]) == 3
    assert "no browser here" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        browse.main(["file:///etc/passwd"])
