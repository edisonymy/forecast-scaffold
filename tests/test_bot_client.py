"""Unit tests for the stdlib Metaculus client's transport behavior (all HTTP mocked)."""

from __future__ import annotations

import io
import json
import sys
import urllib.error
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bot"))

import metaculus  # noqa: E402
import run_bot  # noqa: E402
from metaculus import MetaculusClient  # noqa: E402


class TestOpenPostsPagination:
    """The already-forecasted filter runs client-side AFTER the fetch: stopping at one
    page would silently hide new wave questions once more than a pageful is open."""

    def test_follows_next_until_limit(self) -> None:
        client = MetaculusClient(token="t")
        calls: list[dict[str, Any]] = []

        def fake_request(method: str, path: str, *, params: Any = None,
                         body: Any = None) -> Any:
            calls.append(dict(params))
            batch = [{"id": params["offset"] + i} for i in range(params["limit"])]
            return {"results": batch, "next": "cursor"}

        client._request = fake_request  # type: ignore[method-assign]
        posts = client.open_posts("tourn", limit=150)
        assert len(posts) == 150
        assert [c["offset"] for c in calls] == [0, 100]
        assert [c["limit"] for c in calls] == [100, 50]

    def test_stops_when_api_reports_no_next_page(self) -> None:
        client = MetaculusClient(token="t")
        client._request = (  # type: ignore[method-assign]
            lambda *a, **k: {"results": [{"id": 1}, {"id": 2}], "next": None}
        )
        assert len(client.open_posts("tourn", limit=100)) == 2

    def test_stops_on_empty_batch(self) -> None:
        client = MetaculusClient(token="t")
        client._request = (  # type: ignore[method-assign]
            lambda *a, **k: {"results": [], "next": "cursor"}
        )
        assert client.open_posts("tourn") == []

    @pytest.mark.parametrize("page", [None, {}, {"results": None}, {"results": {}}])
    def test_a_broken_page_is_not_a_successful_empty_tournament(self, page):
        client = MetaculusClient(token="t")
        client._request = lambda *a, **k: page
        with pytest.raises(metaculus.IncompletePostList, match="results list"):
            client.open_posts("season")


class TestCollectOpenPosts:
    """--tournament may be a comma-separated list (season + MiniBench); the union must
    dedupe cross-listed posts and leave single-slug behaviour unchanged."""

    def test_mid_tick_listings_share_the_remaining_time(self, monkeypatch, tmp_path):
        elapsed = 0.0
        limits = []

        def advance(seconds):
            nonlocal elapsed
            elapsed += seconds

        def listing(request, timeout):
            limits.append(timeout)
            if elapsed:
                advance(timeout)
                raise TimeoutError
            posts = [{"id": i, "question": {"id": i}} for i in (1, 2)]
            return io.BytesIO(json.dumps({"results": posts}).encode())

        monkeypatch.setattr(metaculus.urllib.request, "urlopen", listing)
        monkeypatch.setattr(metaculus.time, "sleep", advance)
        monkeypatch.setattr(metaculus.time, "monotonic", lambda: elapsed)
        monkeypatch.setattr(run_bot, "forecast_question", lambda *args: advance(330) or True)
        assert run_bot.main(["--dry-run", "--no-discover", "--tournament", "one,two,three",
                             "--deadline-minutes", "6", "--journal", str(tmp_path / "j")]) == 0
        assert limits == [60, 60, 60, 30] and elapsed == 360

    @staticmethod
    def _client(by_slug: dict[str, list[dict[str, Any]]]) -> MetaculusClient:
        client = MetaculusClient(token="t")
        client.open_posts = (  # type: ignore[method-assign]
            lambda slug, *, limit=100: list(by_slug.get(slug, []))
        )
        return client

    def test_single_slug_unchanged(self) -> None:
        client = self._client({"season": [{"id": 1}, {"id": 2}]})
        assert run_bot.collect_open_posts(client, "season", 100) == [{"id": 1}, {"id": 2}]

    def test_union_dedupes_cross_listed_posts(self) -> None:
        client = self._client({
            "season": [{"id": 1}, {"id": 2}],
            "minibench": [{"id": 2}, {"id": 3}],  # id 2 is cross-listed
        })
        posts = run_bot.collect_open_posts(client, "season, minibench", 100)
        assert [p["id"] for p in posts] == [1, 2, 3]

    def test_blank_slugs_ignored(self) -> None:
        client = self._client({"season": [{"id": 1}]})
        assert run_bot.collect_open_posts(client, "season,,  ", 100) == [{"id": 1}]

    def test_fetch_is_not_truncated_to_limit(self) -> None:
        # 2026-09-21/22: --limit truncated the API's first page before the close-time sort
        # and the already-forecasted filter. The fetch now asks for far more than --limit;
        # main() cuts the work queue instead.
        asked: list[int] = []
        client = MetaculusClient(token="t")

        def open_posts(slug: str, *, limit: int = 100) -> list[dict[str, Any]]:
            asked.append(limit)
            return [{"id": i} for i in range(5)]

        client.open_posts = open_posts  # type: ignore[method-assign]
        posts = run_bot.collect_open_posts(client, "season", 2)
        assert len(posts) == 5
        assert asked == [run_bot.OPEN_POSTS_FETCH_CAP]

    def test_unknown_slug_is_isolated_not_fatal(
        self, capsys: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A pre-entered next-quarter round names its slug before Metaculus creates the
        # tournament; that slug erroring must cost only its own batch, never the run.
        monkeypatch.setattr(run_bot, "OPEN_POSTS_RETRY_DELAY_S", 0.0)
        client = MetaculusClient(token="t")

        def open_posts(slug: str, *, limit: int = 100) -> list[dict[str, Any]]:
            if slug == "market-pulse-26q4":
                raise RuntimeError("404 tournament not found")
            return [{"id": 1}]

        client.open_posts = open_posts  # type: ignore[method-assign]
        posts = run_bot.collect_open_posts(client, "season,market-pulse-26q4", 100)
        assert [p["id"] for p in posts] == [1]
        out = capsys.readouterr().out
        assert "market-pulse-26q4" in out and "skipping this slug" in out


    def test_transient_slug_failure_is_retried_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 2026-09-26: one read timeout dropped fall-futureeval-2026 from a whole tick.
        monkeypatch.setattr(run_bot, "OPEN_POSTS_RETRY_DELAY_S", 0.0)
        client = MetaculusClient(token="t")
        calls: list[str] = []

        def open_posts(slug: str, *, limit: int = 100) -> list[dict[str, Any]]:
            calls.append(slug)
            if slug == "season" and calls.count("season") == 1:
                raise metaculus.MetaculusError("GET /posts/ -> The read operation timed out")
            return [{"id": 1 if slug == "season" else 2}]

        client.open_posts = open_posts  # type: ignore[method-assign]
        errors: list[str] = []
        posts = run_bot.collect_open_posts(client, "season,minibench", 100, errors)
        assert sorted(p["id"] for p in posts) == [1, 2]
        assert errors == [] and calls.count("season") == 2

    def test_persistent_slug_failure_is_reported_after_one_retry(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(run_bot, "OPEN_POSTS_RETRY_DELAY_S", 0.0)
        client = MetaculusClient(token="t")
        calls: list[str] = []

        def open_posts(slug: str, *, limit: int = 100) -> list[dict[str, Any]]:
            calls.append(slug)
            raise metaculus.MetaculusError("GET /posts/ -> HTTP 503: down")

        client.open_posts = open_posts  # type: ignore[method-assign]
        errors: list[str] = []
        assert run_bot.collect_open_posts(client, "season", 100, errors) == []
        assert calls == ["season", "season"] and len(errors) == 1


    @pytest.mark.parametrize("recovers", [False, True])
    def test_partial_listing_used_only_if_the_normal_retry_fails(self, monkeypatch, recovers):
        monkeypatch.setattr(run_bot, "OPEN_POSTS_RETRY_DELAY_S", 0.0)
        client = MetaculusClient(token="t")
        calls = []

        def request(method, path, *, params):
            slug, offset = params["tournaments"], params["offset"]
            calls.append((slug, offset))
            if slug == "other":
                return {"results": [{"id": 1, "source": "complete"}, {"id": 1}]}
            if calls.count(("season", 0)) == 2:
                if recovers:
                    return {"results": [{"id": 3}]}
                raise metaculus.MetaculusError("GET /posts/ -> HTTP 503: down")
            if not offset:
                return {"results": [{"id": 1}, {"id": 2}], "next": "page2"}
            raise metaculus.MetaculusError("GET /posts/ -> read timed out")

        client._request = request
        errors = []
        posts = run_bot.collect_open_posts(client, "season,other", 100, errors)
        assert calls == [("season", 0), ("season", 2), ("other", 0), ("season", 0)]
        assert posts == [{"id": 1, "source": "complete"}, {"id": 3 if recovers else 2}]
        assert len(errors) == (0 if recovers else 1)

    def test_bad_member_does_not_hide_siblings_and_newer_partial_wins(self, monkeypatch):
        monkeypatch.setattr(run_bot, "OPEN_POSTS_RETRY_DELAY_S", 0.0)
        client = MetaculusClient(token="t")
        pages = iter([
            {"results": [{"id": 1}, None, {"id": 2}]},
            {"results": [{"id": 1, "new": True}, {"id": []}, {"id": 3}]},
        ])
        client._request = lambda *a, **k: next(pages)
        errors = []
        posts = run_bot.collect_open_posts(client, "season", 100, errors)
        assert posts == [{"id": 1, "new": True}, {"id": 2}, {"id": 3}]
        assert len(errors) == 1 and "malformed post" in errors[0]


class TestTransientRetry:
    def test_post_accepted_before_a_body_timeout_is_not_repeated(self, monkeypatch):
        calls = []

        class Accepted(io.BytesIO):
            status = 201

            def read(self, *args):
                raise TimeoutError

        def reply(request, timeout):
            calls.append(request.get_method())
            return Accepted() if len(calls) == 1 else io.BytesIO()

        monkeypatch.setattr(metaculus.urllib.request, "urlopen", reply)
        monkeypatch.setattr(metaculus.time, "sleep", lambda _: None)
        MetaculusClient(token="t").submit_binary(123, 0.4)
        assert calls == ["POST"]

    @pytest.mark.parametrize("payload", [b'{"partial":', b'\xff', b"<html>busy</html>"])
    def test_invalid_reply_is_a_platform_error_without_reposting(
        self, monkeypatch: pytest.MonkeyPatch, payload: bytes,
    ) -> None:
        calls = []

        def reply(request: Any, timeout: int = 60) -> io.BytesIO:
            calls.append(request.get_method())
            return io.BytesIO(payload)

        monkeypatch.setattr(metaculus.urllib.request, "urlopen", reply)
        with pytest.raises(metaculus.MetaculusError, match="invalid JSON response") as error:
            MetaculusClient(token="t").submit_binary(123, 0.4)
        assert run_bot.is_transient_platform_error(error.value)
        assert calls == ["POST"] and "busy" not in str(error.value)

    def test_empty_success_body_is_still_accepted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(metaculus.urllib.request, "urlopen",
                            lambda *args, **kwargs: io.BytesIO(b""))
        assert MetaculusClient(token="t").submit_binary(123, 0.4) is None

    def test_read_timeout_is_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # A timeout while reading the body is a bare TimeoutError, not a URLError.
        monkeypatch.setattr(metaculus.time, "sleep", lambda s: None)
        attempts = {"n": 0}

        class FakeResponse:
            def __enter__(self) -> FakeResponse:
                return self

            def __exit__(self, *args: Any) -> bool:
                return False

            def read(self) -> bytes:
                attempts["n"] += 1
                if attempts["n"] < 3:
                    raise TimeoutError("The read operation timed out")
                return b"{}"

        monkeypatch.setattr(metaculus.urllib.request, "urlopen",
                            lambda request, timeout=60: FakeResponse())
        assert MetaculusClient(token="t")._request("GET", "/posts/") == {}
        assert attempts["n"] == 3

    def test_exhausted_read_timeout_is_a_transient_metaculus_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(metaculus.time, "sleep", lambda s: None)

        def fake_urlopen(request: Any, timeout: int = 60) -> Any:
            raise TimeoutError("The read operation timed out")

        monkeypatch.setattr(metaculus.urllib.request, "urlopen", fake_urlopen)
        with pytest.raises(metaculus.MetaculusError) as info:
            MetaculusClient(token="t")._request("GET", "/posts/")
        assert run_bot.is_transient_platform_error(info.value)

    def test_retry_after_header_is_honored_and_capped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A 429 whose Retry-After exceeds the old fixed backoff used to exhaust all
        # attempts pointlessly; a huge one must not stall the hourly cron either.
        sleeps: list[float] = []
        monkeypatch.setattr(metaculus.time, "sleep", lambda s: sleeps.append(s))
        attempts = {"n": 0}

        class FakeResponse:
            def __enter__(self) -> FakeResponse:
                return self

            def __exit__(self, *args: Any) -> bool:
                return False

            def read(self) -> bytes:
                return b'{"ok": true}'

        def fake_urlopen(request: Any, timeout: int = 60) -> FakeResponse:
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise urllib.error.HTTPError(
                    "url", 429, "too many", {"Retry-After": "120"}, io.BytesIO(b""))
            return FakeResponse()

        monkeypatch.setattr(metaculus.urllib.request, "urlopen", fake_urlopen)
        client = MetaculusClient(token="t")
        assert client._request("GET", "/posts/") == {"ok": True}
        assert sleeps == [30.0, 30.0]  # honored but capped

    def test_cloudflare_origin_errors_are_retried(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(metaculus.time, "sleep", lambda s: None)
        attempts = {"n": 0}

        class FakeResponse:
            def __enter__(self) -> FakeResponse:
                return self

            def __exit__(self, *args: Any) -> bool:
                return False

            def read(self) -> bytes:
                return b"{}"

        def fake_urlopen(request: Any, timeout: int = 60) -> FakeResponse:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise urllib.error.HTTPError("url", 522, "origin timeout", {},
                                             io.BytesIO(b""))
            return FakeResponse()

        monkeypatch.setattr(metaculus.urllib.request, "urlopen", fake_urlopen)
        client = MetaculusClient(token="t")
        assert client._request("GET", "/posts/") == {}
        assert attempts["n"] == 2


class TestTournaments:
    """MetaculusClient.tournaments() backs seasonal slug auto-discovery in run_bot."""

    def test_hits_the_public_tournaments_endpoint(self) -> None:
        client = MetaculusClient(token="t")
        calls: list[dict[str, Any]] = []

        def fake_request(method: str, path: str, *, params: Any = None,
                         body: Any = None) -> Any:
            calls.append({"method": method, "path": path, "params": params})
            return [{"id": 1, "slug": "summer-futureeval-2026"}]

        client._request = fake_request  # type: ignore[method-assign]
        result = client.tournaments()
        assert result == [{"id": 1, "slug": "summer-futureeval-2026"}]
        assert calls == [
            {"method": "GET", "path": "/projects/tournaments/", "params": {"limit": 300}}
        ]

    def test_custom_limit_is_forwarded(self) -> None:
        client = MetaculusClient(token="t")
        seen: dict[str, Any] = {}

        def fake_request(method: str, path: str, *, params: Any = None,
                         body: Any = None) -> Any:
            seen.update(params or {})
            return []

        client._request = fake_request  # type: ignore[method-assign]
        client.tournaments(limit=50)
        assert seen == {"limit": 50}

    def test_tolerates_a_paginated_dict_response(self) -> None:
        # The endpoint returns a bare list today; read defensively in case that shifts.
        client = MetaculusClient(token="t")
        client._request = (  # type: ignore[method-assign]
            lambda *a, **k: {"results": [{"id": 2}]}
        )
        assert client.tournaments() == [{"id": 2}]

    def test_none_response_is_an_empty_list(self) -> None:
        client = MetaculusClient(token="t")
        client._request = lambda *a, **k: None  # type: ignore[method-assign]
        assert client.tournaments() == []


def test_closes_within_hours() -> None:
    from datetime import UTC, datetime
    now = datetime(2026, 9, 21, 22, 0, tzinfo=UTC)
    soon = {"scheduled_close_time": "2026-09-21T23:00:00Z"}
    later = {"scheduled_close_time": "2026-09-22T12:00:00Z"}
    assert run_bot.closes_within_hours({}, soon, 3, now=now)
    assert not run_bot.closes_within_hours({}, later, 3, now=now)
    assert run_bot.closes_within_hours(soon, {}, 3, now=now)  # post-level fallback
    assert not run_bot.closes_within_hours({}, {}, 3, now=now)  # unknown close: not urgent

    past = {"scheduled_close_time": "2026-09-21T21:00:00Z"}
    assert run_bot.closes_within_hours({}, past, 0.0, now=now)  # already closed
    assert not run_bot.closes_within_hours({}, soon, 0.0, now=now)


def test_malformed_post_does_not_hide_later_pages():
    client = MetaculusClient(token="t")
    offsets = []

    def request(method, path, params=None, **kw):
        offsets.append(params["offset"])
        if params["offset"] == 0:
            return {"results": [{"id": 1}, {"id": None}, {"id": 2}], "next": "p2"}
        return {"results": [{"id": 3}], "next": None}

    client._request = request
    with pytest.raises(metaculus.IncompletePostList, match="malformed post") as exc:
        client.open_posts("season", limit=100)
    assert offsets == [0, 3]  # offset counts the skipped post, so nothing is re-read
    assert [p["id"] for p in exc.value.posts] == [1, 2, 3]
