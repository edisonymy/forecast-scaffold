"""The last check before a public journal or artifact: no credential's value in it."""

import base64
import random
import urllib.parse
from pathlib import Path

import pytest

from scripts import scan_for_secrets as scan


@pytest.fixture
def value(monkeypatch) -> str:
    made = "".join(random.choices("abcXYZ0189-_/+", k=random.randint(30, 60)))
    monkeypatch.setenv("SOME_KEY", made)
    return made


def disguises(value: str) -> list[str]:
    encoded = [base64.b64encode((before + value + after).encode()).decode()
               for before in ("", "k", "ke", "key=") for after in ("", "!", "!!", "\n")]
    return [value, f"x{value}x", value[::-1], value.encode().hex(), value.encode().hex().upper(),
            urllib.parse.quote(value, safe=""), *encoded,
            *(e.replace("+", "-").replace("/", "_") for e in encoded)]


@pytest.mark.parametrize("_", range(20))
def test_a_value_is_found_plain_and_disguised(value, tmp_path: Path, capsys, _):
    for text in disguises(value):
        (tmp_path / "a.json").write_text(f'{{"reasoning": "{text}"}}', encoding="utf-8")
        assert scan.main([str(tmp_path), "--", "SOME_KEY"]) == 3, text
    assert value not in capsys.readouterr().out


def test_a_clean_journal_passes_and_an_unreadable_one_does_not(value, tmp_path: Path):
    (tmp_path / "a.json").write_text("nothing here", encoding="utf-8")
    assert scan.main([str(tmp_path), "--", "SOME_KEY", "UNSET_KEY"]) == 0
    assert scan.main([str(tmp_path / "missing"), "--", "SOME_KEY"]) == 2
