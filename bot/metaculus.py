"""Minimal stdlib Metaculus API client for the tournament bot.

Endpoints and payload shapes follow the Metaculus API as documented publicly and used by
the official bot template (July 2026): list posts with a tournament filter, fetch post
details, submit forecasts per question type, post comments. Auth is a
``Authorization: Token <METACULUS_TOKEN>`` header. Response shapes shift occasionally —
everything here reads defensively and this file is the only place that knows the API.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

BASE_URL = "https://www.metaculus.com/api"


class MetaculusError(RuntimeError):
    pass


class IncompletePostList(MetaculusError):
    """A listing failed. Preserve any usable posts without reporting it as complete."""

    def __init__(self, message: str, posts: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.posts = posts


class MetaculusClient:
    def __init__(self, token: str | None = None, base_url: str = BASE_URL) -> None:
        self.token = token or os.environ.get("METACULUS_TOKEN", "")
        self.base_url = base_url.rstrip("/")

    # -- transport ---------------------------------------------------------
    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any | None = None,
        deadline: float | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        # Cloudflare rejects urllib's default user agent (error 1010).
        request.add_header(
            "User-Agent",
            "forecast-scaffold-bot/0.1 (+https://github.com/edisonymy/forecast-scaffold)",
        )
        if self.token:
            request.add_header("Authorization", f"Token {self.token}")
        # Transient-fault retry: GETs are idempotent and forecast submission is
        # latest-wins per question, so both retry on 429/5xx/network blips — an hourly
        # unattended cron cannot afford one blip failing a question (which would also
        # trigger the workflow's paid-fallback rerun). Comment creation is NOT retried:
        # duplicating a public comment is worse than dropping a private one.
        retriable = method == "GET" or path == "/questions/forecast/"
        attempts = 3 if retriable else 1

        def bounded(seconds: float) -> float:
            if deadline is None:
                return seconds
            left = deadline - time.monotonic()
            if left <= 0:
                raise MetaculusError(f"{method} {path} -> listing deadline reached")
            return min(seconds, left)

        payload = b""
        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(request, timeout=bounded(60)) as response:
                    # Neither write uses the response body. A lost body must not replay a POST.
                    if method == "POST" and getattr(response, "status", None) in range(200, 300):
                        return None
                    payload = response.read()
                break
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:500]
                # 520/522/524 are Cloudflare origin blips — as transient as a 502 here.
                if attempt + 1 < attempts and exc.code in (429, 500, 502, 503, 504,
                                                           520, 522, 524):
                    delay = 2.0 * (attempt + 1)
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    if retry_after:
                        # Honor a parseable Retry-After (429s often carry one), capped —
                        # an hourly cron would rather fail than sleep for minutes.
                        with contextlib.suppress(ValueError):
                            delay = min(float(retry_after), 30.0)
                    time.sleep(bounded(delay))
                    continue
                raise MetaculusError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc
            except urllib.error.URLError as exc:
                if attempt + 1 < attempts:
                    time.sleep(bounded(2 * (attempt + 1)))
                    continue
                raise MetaculusError(f"{method} {path} -> {exc.reason}") from exc
            except (TimeoutError, ConnectionError, http.client.HTTPException) as exc:
                # [ADDED 2026-09-26] A timeout while READING the response is a bare
                # TimeoutError, not a URLError, so it skipped the retry above: one slow
                # Metaculus response on 2026-09-26 dropped the whole Fall tournament from a
                # tick. Same for a reset connection or a truncated body.
                if attempt + 1 < attempts:
                    time.sleep(bounded(2 * (attempt + 1)))
                    continue
                raise MetaculusError(f"{method} {path} -> {exc or type(exc).__name__}") from exc
        try:
            return json.loads(payload.decode("utf-8")) if payload else None
        except ValueError as exc:
            # A broken response is a platform fault, never a strike against the
            # question. An ambiguous POST may already have landed. Do not resend.
            raise MetaculusError(f"{method} {path} -> invalid JSON response") from exc

    # -- reads -------------------------------------------------------------
    def open_posts(self, tournament: str | int, *, limit: int = 100,
                   deadline: float | None = None) -> list[dict[str, Any]]:
        """Open posts in a tournament, with their nested question payloads.

        Follows pagination up to ``limit`` total: the already-forecasted filter runs
        client-side AFTER this fetch, so stopping at one page would silently hide new
        wave questions whenever more than a pageful of posts is open."""
        results: list[dict[str, Any]] = []
        offset = 0  # posts the API has returned, malformed ones included
        malformed = 0
        while offset < limit:
            try:
                page = self._request(
                    "GET",
                    "/posts/",
                    params={
                        "tournaments": tournament,
                        "statuses": "open",
                        "limit": min(limit - offset, 100),
                        "offset": offset,
                        "with_cp": "true",
                    },
                    **({"deadline": deadline} if deadline is not None else {}),
                )
            except (MetaculusError, ValueError) as exc:
                if not results:
                    raise
                raise IncompletePostList(str(exc), results) from exc
            batch = page.get("results") if isinstance(page, dict) else None
            if not isinstance(batch, list):
                raise IncompletePostList("GET /posts/ -> missing results list", results)
            valid = [p for p in batch
                     if isinstance(p, dict) and isinstance(p.get("id"), int | str)]
            results.extend(valid)
            offset += len(batch)
            # Skip a malformed post but keep paging: stopping here would hide every
            # later page's questions. It is still reported once all pages are read.
            malformed += len(batch) - len(valid)
            if not batch or not page.get("next"):
                break
        if malformed:
            raise IncompletePostList(
                f"GET /posts/ -> malformed post ({malformed} skipped)", results[:limit])
        return results[:limit]

    def tournaments(self, *, limit: int = 300) -> list[dict[str, Any]]:
        """All tournament projects Metaculus currently lists (public, no auth needed).

        Used to auto-discover the current seasonal FutureEval Bot Tournament slug,
        which doesn't exist until Metaculus creates it each Jan/May/Sept — a hardcoded
        roster slug is stale by construction for the first days of every season. The
        endpoint returns a bare JSON list; the dict-with-``results`` fallback matches
        this file's usual defensiveness in case that ever changes."""
        page = self._request("GET", "/projects/tournaments/", params={"limit": limit})
        if isinstance(page, list):
            return page
        return (page or {}).get("results", [])

    def post_detail(self, post_id: int) -> dict[str, Any]:
        detail: dict[str, Any] = self._request(
            "GET", f"/posts/{post_id}/", params={"with_cp": "true"}
        )
        return detail

    @staticmethod
    def questions_of(post: dict[str, Any]) -> list[dict[str, Any]]:
        """A post carries one question, or several for a group post."""
        if post.get("question"):
            return [post["question"]]
        group = post.get("group_of_questions") or {}
        questions: list[dict[str, Any]] = group.get("questions", [])
        return questions

    @staticmethod
    def community_prediction(question: dict[str, Any]) -> float | None:
        """The recency-weighted community center for a binary question, if visible."""
        try:
            # "latest" is null when a question has no forecasts yet.
            latest = question["aggregations"]["recency_weighted"]["latest"] or {}
            centers = latest.get("centers") or latest.get("forecast_values")
            value = centers[0] if centers else None
            return float(value) if value is not None else None
        except (KeyError, TypeError, IndexError, ValueError, AttributeError):
            return None

    @staticmethod
    def already_forecasted(question: dict[str, Any]) -> bool:
        """Whether a forecast of ours is standing. One that was withdrawn or has expired
        (`end_time` in the past) scores nothing, so its question counts as unforecast."""
        latest = (question.get("my_forecasts") or {}).get("latest")
        if not latest:
            return False
        try:
            return float(latest.get("end_time")) > time.time()
        except (TypeError, ValueError):  # null: it stands until replaced
            return True

    @staticmethod
    def missing_new_option(question: dict[str, Any]) -> bool:
        """During grace, the expiring forecast has a null for the newly added option."""
        latest = (question.get("my_forecasts") or {}).get("latest") or {}
        values = latest.get("forecast_values")
        labels = question.get("all_options_ever")
        options = question.get("options")
        if not (isinstance(labels, list) and isinstance(options, list)
                and isinstance(values, list) and len(labels) == len(values)):
            return False
        try:
            expires = float(latest.get("end_time"))
        except (TypeError, ValueError, OverflowError):
            return False
        # A retired option can also have a null. Only current options need coverage.
        return time.time() < expires < float("inf") and any(
            value is None and label in options for label, value in zip(labels, values, strict=True)
        )

    @staticmethod
    def my_forecast_age_hours(
        question: dict[str, Any], now: float | None = None
    ) -> float | None:
        """Hours since this account's latest forecast on the question; None when never
        forecast — or when the API omits the timestamp, which fails safe for the
        refresh gate: an unknown age is never 'stale enough' to re-spend on."""
        latest = (question.get("my_forecasts") or {}).get("latest") or {}
        stamp = latest.get("start_time") or latest.get("created_at")
        try:
            then = float(stamp)
        except (TypeError, ValueError):
            return None
        now = time.time() if now is None else now
        return max(0.0, (now - then) / 3600.0)

    # -- writes ------------------------------------------------------------
    def submit_binary(self, question_id: int, probability: float) -> None:
        self._submit(question_id, probability_yes=probability)

    def submit_multiple_choice(self, question_id: int, by_option: dict[str, float]) -> None:
        self._submit(question_id, probability_yes_per_category=by_option)

    def submit_cdf(self, question_id: int, cdf: list[float]) -> None:
        self._submit(question_id, continuous_cdf=cdf)

    def _submit(self, question_id: int, **payload: Any) -> None:
        body = [
            {
                "question": question_id,
                "source": "api",
                "probability_yes": payload.get("probability_yes"),
                "probability_yes_per_category": payload.get("probability_yes_per_category"),
                "continuous_cdf": payload.get("continuous_cdf"),
            }
        ]
        self._request("POST", "/questions/forecast/", body=body)

    def comment(self, post_id: int, text: str, *, private: bool = True) -> None:
        self._request(
            "POST",
            "/comments/create/",
            body={
                "text": text,
                "on_post": post_id,
                "is_private": private,
                "included_forecast": True,
            },
        )
