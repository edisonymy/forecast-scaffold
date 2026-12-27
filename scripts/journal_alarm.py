"""Outage alarm for the Metaculus tournament bot.

On 2026-08-01 ``bot.yml`` silently produced nothing for a day and missed 6 questions —
the workflow's own "Alert on trouble" step only fires when a *step* fails, so a run that
reports success while quietly doing nothing (every question skipped, an early exit-0,
the GCP Cloud Scheduler kicker itself going dark) is invisible to it. This script is a
second, independent tripwire, run on its own hourly schedule rather than piggybacked on
``bot.yml``'s own dispatches, so it keeps checking even while the bot workflow is the
thing that's broken.

Any of these raises the alarm:

  (a) no *successful* run of the tournament workflow within ``run_gap_hours`` — catches
      a broken workflow (expired token, dependency break, the external kicker going
      quiet) even before it shows up in the journal.
  (b) an open tournament question still has NO forecast from this bot account
      ``grace_minutes`` (6h) after it opened, or within ``imminent_minutes`` of closing —
      catches a workflow that reports green while doing nothing (2026-09-21: 2.5h of
      green ticks, 0 forecasts, questions missed).
      [CHANGED 2026-09-22] This used to be "open questions + journal silent for N hours",
      which never fired (anonymous reads 403 -> "unknown") and, once authenticated,
      would have fired all day: standing forecasts make journal quiet normal.
  (c) discovery or a tournament listing failed, so coverage cannot be verified.

Everything here is read-only: no network write, no journal write, no git action. The CLI
prints its reason and exits 1 to alarm, 0 otherwise, so a workflow step can gate an issue
on its exit code.

Usage: python scripts/journal_alarm.py --journal bot/journal/forecasts.jsonl \
    --tournaments minibench,summer-futureeval-2026
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bot"))

import run_bot  # noqa: E402
from metaculus import MetaculusClient  # noqa: E402

DEFAULT_JOURNAL = ROOT / "bot" / "journal" / "forecasts.jsonl"
BASE_URL = "https://www.metaculus.com/api"
USER_AGENT = "forecast-scaffold-journal-alarm/0.1 (+https://github.com/edisonymy/forecast-scaffold)"


def newest_forecast_at(journal_path: str | Path) -> datetime | None:
    """Latest ``forecast_at`` across Metaculus rows in the journal, or None.

    Tolerates a missing file and malformed/partial lines (a crash mid-append should
    never make the alarm itself blow up) by simply skipping them.
    """
    newest: datetime | None = None
    try:
        with Path(journal_path).open(encoding="utf-8") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, dict):
                    continue
                source = row.get("source")
                if not isinstance(source, dict) or source.get("platform") != "metaculus":
                    continue
                stamp = row.get("forecast_at")
                if not isinstance(stamp, str):
                    continue
                try:
                    when = datetime.fromisoformat(stamp)
                except ValueError:
                    continue
                if newest is None or when > newest:
                    newest = when
    except OSError:
        return None
    return newest


#: open_question_count's verdict when Metaculus rejects the token (401/403). The bot uses the
#: same token, so it is blind too — a total outage that must alarm, not read as "unknown".
AUTH_REJECTED = -2
PAGE_SIZE = 100
MIN_AGE_MINUTES = 15.0  # an unforecast question younger than this is not yet a miss
RETRY_DELAY_S = 10.0
MAX_PAGES = 10  # 1000 open posts per slug: far past any season's open set


def _read(request: urllib.request.Request) -> dict:
    """One JSON page. A single slow or broken reply must not raise a false alarm."""
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except (OSError, http.client.HTTPException, ValueError) as exc:
            refused = isinstance(exc, urllib.error.HTTPError) and 400 <= exc.code < 500
            if attempt == 2 or (refused and exc.code != 429):
                raise
            time.sleep(RETRY_DELAY_S)
    raise AssertionError("unreachable")


def open_question_count(
    slugs: list[str],
    *,
    grace_minutes: float = 360.0,
    imminent_minutes: float = 90.0,
    now: datetime | None = None,
    skip: set[str] | None = None,
) -> int:
    """Open questions this bot account has NOT forecast that look like a coverage failure:
    closing within ``imminent_minutes`` (about to be missed), or open for more than
    ``grace_minutes`` (a healthy bot works through even a big wave well inside that).

    Needs the bot's ``METACULUS_TOKEN`` (Metaculus 403s anonymous ``/posts/`` reads) and
    ``with_cp=true`` — without it the API omits ``my_forecasts`` and EVERY question would
    look unforecast. A question with no parsable ``open_time`` counts as old (fail loud).
    Report unreadable slugs and keep checking the others. If the count would be zero
    but coverage is unknown, return -1 instead.
    """
    now = now or datetime.now(UTC)
    token = os.environ.get("METACULUS_TOKEN", "")
    if skip is None:
        skip = {t.strip() for t in os.environ.get("SKIP_POSTS", "").split(",") if t.strip()}
    total = 0
    read_any = False
    incomplete = False
    for raw_slug in slugs:
        slug = raw_slug.strip()
        if not slug:
            continue
        try:
            # [ADDED 2026-09-26] Follow pagination (bounded): a season with more than 100
            # open posts used to hide every question past the first page from the alarm.
            for page in range(MAX_PAGES):
                query = urllib.parse.urlencode(
                    {"tournaments": slug, "statuses": "open", "limit": PAGE_SIZE,
                     "offset": page * PAGE_SIZE, "with_cp": "true"}
                )
                request = urllib.request.Request(f"{BASE_URL}/posts/?{query}")
                request.add_header("User-Agent", USER_AGENT)
                if token:
                    request.add_header("Authorization", f"Token {token}")
                payload = _read(request)
                results = payload["results"]
                if not isinstance(results, list):
                    raise ValueError("missing results list")
                for post in results:
                    # The bot's --skip-posts ban list (bot.yml SKIP_POSTS): a banned post is
                    # never forecast by design, so it must not read as a coverage failure.
                    if str(post.get("id")) in skip:
                        continue
                    if post.get("question"):
                        questions = [post["question"]]
                    else:
                        group = post.get("group_of_questions") or {}
                        questions = group.get("questions") or []
                    total += sum(
                        1 for q in questions
                        if isinstance(q, dict) and q.get("status") == "open"
                        and str(q.get("id")) not in skip
                        and not MetaculusClient.already_forecasted(q)
                        and (_opened_minutes_ago(q, now) > grace_minutes
                             # [2026-09-26] Fall windows are as short as 90 min, so "closes
                             # within 90" alone fired the moment a question opened; give
                             # the bot one tick's latency first.
                             or (_closes_in_minutes(q, post, now) < imminent_minutes
                                 and _opened_minutes_ago(q, now) > MIN_AGE_MINUTES))
                    )
                # Metaculus links a next page even from the last one, which is then empty.
                if not results or not payload.get("next"):
                    break
                if page + 1 == MAX_PAGES:
                    raise ValueError("incomplete pagination")
        except urllib.error.HTTPError as exc:
            print(f"could not check tournament {slug!r} (HTTP {exc.code})")
            if exc.code in (401, 403):
                return AUTH_REJECTED  # a dead token blinds the bot too: alarm, never "unknown"
            # As in the bot: a next-quarter round may be entered before Metaculus creates it.
            incomplete |= exc.code not in (400, 404) or slug.lower() == "minibench"
            continue
        except (OSError, http.client.HTTPException, ValueError, KeyError,
                TypeError, AttributeError) as exc:
            print(f"could not check tournament {slug!r} ({type(exc).__name__})")
            incomplete = True
            continue
        read_any = True
    return total if total or (read_any and not incomplete) else -1


def _closes_in_minutes(question: dict, post: dict, now: datetime) -> float:
    stamp = question.get("scheduled_close_time") or post.get("scheduled_close_time")
    try:
        closes = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return float("inf")
    if closes.tzinfo is None:
        closes = closes.replace(tzinfo=UTC)
    return (closes - now).total_seconds() / 60.0


def _opened_minutes_ago(question: dict, now: datetime) -> float:
    stamp = question.get("open_time")
    try:
        opened = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return float("inf")
    if opened.tzinfo is None:
        opened = opened.replace(tzinfo=UTC)
    return (now - opened).total_seconds() / 60.0


def last_successful_run_age_hours(workflow: str = "bot.yml") -> float | None:
    """Hours since the last successful run of ``workflow``, via ``gh run list``.

    None whenever this can't be answered confidently — ``gh`` missing/unauthenticated,
    a nonzero exit, unparsable JSON, or no runs listed at all — so callers fall
    back to the journal-silence tripwire instead of alarming on a tooling hiccup.
    """
    try:
        result = subprocess.run(
            # [CHANGED 2026-09-26] No server-side --status filter: on 2026-09-25 the
            # filtered query answered "last success 20-36h ago" while every 10-minute
            # tick was green (non-monotonic ages, so a lagging filtered index), and the
            # alarm cried wolf for a day. The plain list is newest-first; filter here.
            [
                "gh", "run", "list",
                f"--workflow={workflow}",
                "--limit", "100",
                "--json", "conclusion,updatedAt",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    try:
        rows = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(rows, list):
        return None
    successes = [r for r in rows if isinstance(r, dict) and r.get("conclusion") == "success"]
    if not successes:
        # 100 runs with no success is ~17h of failing 10-minute ticks: report the oldest
        # listed run's age as a lower bound instead of going quiet.
        return None if not rows else _age_hours(rows[-1])
    # updatedAt = completion time: a long (85-min) tick started 2h ago is not an outage.
    return _age_hours(successes[0])


def _age_hours(row: object) -> float | None:
    stamp = row.get("updatedAt") if isinstance(row, dict) else None
    if not isinstance(stamp, str):
        return None
    try:
        created = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0.0, (datetime.now(UTC) - created).total_seconds() / 3600.0)


def evaluate(
    newest_at: datetime | None,
    open_count: int,
    run_age_h: float | None,
    now: datetime,
    *,
    silence_hours: float = 3.0,
    run_gap_hours: float = 3.0,
) -> tuple[bool, str]:
    """Decide whether the bot looks broken, and why. ``newest_at``/``silence_hours`` are
    kept for the report line only; coverage is judged by ``open_count`` (see
    open_question_count).

    A recent successful run cannot rule out a coverage failure when the probe failed.
    """
    if run_age_h is not None and run_age_h > run_gap_hours:
        return True, f"no successful bot run for {run_age_h:.1f}h"

    if open_count == AUTH_REJECTED:
        return True, "Metaculus rejects METACULUS_TOKEN (401/403): the bot cannot see questions"
    if open_count == -1:
        return True, "tournament coverage unknown: could not complete the Metaculus check"
    if open_count > 0:
        # open_count already means "open, never forecast, past the grace window" — any
        # such question is a coverage failure whatever the journal says.
        return True, f"{open_count} open question(s) still have no forecast from the bot"

    run_desc = "unknown" if run_age_h is None else f"{run_age_h:.1f}h ago"
    return False, f"ok: last successful run {run_desc}, {open_count} open question(s)"


def _default_tournaments() -> list[str]:
    tournament_id = os.environ.get("TOURNAMENT_ID", "")
    extra = os.environ.get("EXTRA_TOURNAMENTS", "")
    raw = f"{tournament_id},{extra},minibench"
    slugs: dict[str, None] = {}
    for slug in raw.split(","):
        slug = slug.strip()
        if slug:
            slugs.setdefault(slug, None)
    return list(slugs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, default=DEFAULT_JOURNAL)
    parser.add_argument(
        "--tournaments",
        default=None,
        help="Comma-separated slugs (default: configured, MiniBench and discovered tournaments)",
    )
    parser.add_argument("--workflow", default="bot.yml")
    parser.add_argument("--silence-hours", type=float, default=3.0)
    parser.add_argument("--grace-minutes", type=float, default=360.0)
    parser.add_argument("--imminent-minutes", type=float, default=90.0)
    parser.add_argument("--run-gap-hours", type=float, default=3.0)
    args = parser.parse_args(argv)

    discovery_failed = False
    if args.tournaments is not None:
        slugs = args.tournaments.split(",")
    else:
        slugs = _default_tournaments()
        now = datetime.now(UTC)
        try:
            projects = MetaculusClient().tournaments()
            valid = [p for p in projects if isinstance(p, dict)]
            if not valid or len(valid) != len(projects):
                print("tournament discovery returned an empty or malformed list")
                discovery_failed = True
            discovered = run_bot.discover_seasonal_slugs(valid, now)
            if cup_from := os.environ.get("CUP_FROM"):
                start = datetime.fromisoformat(cup_from).replace(tzinfo=UTC)
                discovered += run_bot.discover_cup_slugs(valid, now, start)
            slugs = run_bot.merged_tournament_slugs(",".join(slugs), discovered).split(",")
        except Exception as exc:  # discovery must never stop the configured checks
            print(f"tournament discovery failed ({type(exc).__name__})")
            discovery_failed = True

    newest_at = newest_forecast_at(args.journal)
    open_count = open_question_count(
        slugs, grace_minutes=args.grace_minutes, imminent_minutes=args.imminent_minutes
    )
    if discovery_failed and open_count == 0:
        open_count = -1
    run_age_h = last_successful_run_age_hours(args.workflow)

    alarm, reason = evaluate(
        newest_at,
        open_count,
        run_age_h,
        datetime.now(UTC),
        silence_hours=args.silence_hours,
        run_gap_hours=args.run_gap_hours,
    )
    print(reason)
    return 1 if alarm else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
