#!/usr/bin/env python3
"""Where does the bot stand? Leaderboard rank per tournament, read-only.

The resolutions overlay knows our own score on every question but not which tournament a
question belongs to, nor what anyone else scored — so "+10 a question" cannot be told apart
from "rank 150". This asks the platform directly, for every bot tournament that started in
the last ``--since-days`` days:

  * the leaderboard: our rank, score, coverage, the leaders, the prize line, and where
    Metaculus's own single-model baseline bots (``metac-*``) rank — the cleanest public
    read on which underlying model is strongest right now;
  * the tournament's questions joined to the overlay: how many we never forecast, and our
    mean spot peer score by question type.

Needs ``METACULUS_TOKEN`` and egress to metaculus.com, so it runs in CI
(list-forecasts.yml), not in an authoring session.

Usage:
    python bench/standing.py                      # recent bot tournaments in the public list
    python bench/standing.py --slugs minibench-2026-11-02,minibench-2026-10-19
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot.metaculus import MetaculusClient, MetaculusError  # noqa: E402

OVERLAY = ROOT / "bot" / "journal" / "resolutions.jsonl"
BOT_TOURNAMENT_RE = re.compile(r"(?i)minibench|futureeval|market.?pulse")
ALL_STATUSES = ["open", "closed", "resolved"]
BOT_WORKFLOW = ROOT / ".github" / "workflows" / "bot.yml"


def bot_entries(workflow: Path | None = None) -> list[str]:
    """The tournaments bot.yml enters besides the main one (its EXTRA_TOURNAMENTS line).

    Some have no slug and a name the bot-tournament filter does not match (Animal Futures,
    id 33016), so without this the report silently leaves them out."""
    try:
        text = (workflow or BOT_WORKFLOW).read_text(encoding="utf-8")
    except OSError:
        return []
    m = re.search(r"(?m)^\s*EXTRA_TOURNAMENTS:\s*[\"']?([^\"'#\n]*)", text)
    return [s.strip() for s in m.group(1).split(",") if s.strip()] if m else []


def summarize(leaderboard: dict[str, Any], username: str, *, top: int = 5) -> dict[str, Any]:
    """One leaderboard reduced to the numbers a standing report needs.

    Entries without a user (aggregate rows such as the community prediction) are dropped;
    ``per_q`` divides by the entry's own contribution count, so it compares bots that
    answered different numbers of questions."""
    entries = sorted((e for e in leaderboard.get("entries") or [] if e.get("user")),
                     key=lambda e: e.get("rank") or 10**9)

    def row(entry: dict[str, Any]) -> dict[str, Any]:
        n = entry.get("contribution_count") or 0
        score = entry.get("score") or 0.0
        return {"username": entry["user"].get("username"), "rank": entry.get("rank"),
                "score": score, "n": n, "per_q": score / n if n else None,
                "coverage": entry.get("coverage"), "prize": entry.get("prize") or 0}

    rows = [row(e) for e in entries]
    paid = [r["score"] for r in rows if r["prize"] > 0]
    return {
        "participants": len(rows),
        "finalized": leaderboard.get("finalized"),
        "max_coverage": leaderboard.get("max_coverage"),
        "me": next((r for r in rows if r["username"] == username), None),
        "top": rows[:top],
        "prize_line": min(paid) if paid else None,
        "baselines": [r for r in rows if str(r["username"]).startswith("metac-")][:12],
    }


def recent_bot_tournaments(projects: list[dict[str, Any]], now: datetime,
                           since_days: int) -> list[dict[str, Any]]:
    """Bot tournaments that started inside the window or are still running, newest first.

    "Still running" = started, and `forecasting_end_date` (else `close_date`) not yet passed,
    so a season longer than the window (Fall FutureEval: Sep 28 - Jan 6) stays in the report.
    """
    floor = (now - timedelta(days=since_days)).isoformat()
    today = now.isoformat()

    def wanted(p: dict[str, Any]) -> bool:
        start = str(p.get("start_date") or "")
        if not start or start > today:
            return False
        end = str(p.get("forecasting_end_date") or p.get("close_date") or "")
        return start >= floor or end >= today

    hits = [p for p in projects
            if BOT_TOURNAMENT_RE.search(f"{p.get('slug')} {p.get('name')}") and wanted(p)]
    return sorted(hits, key=lambda p: str(p.get("start_date")), reverse=True)


def load_overlay(path: Path) -> dict[int, dict[str, Any]]:
    rows: dict[int, dict[str, Any]] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                rows[int(row["question_id"])] = row  # append-only file: latest wins
    return rows


def tournament_questions(client: MetaculusClient, slug: str) -> list[dict[str, Any]]:
    questions: list[dict[str, Any]] = []
    offset = 0
    while True:
        # Metaculus only prefetches my_forecasts with this flag. Without it, any
        # forecast newer than the local resolution sync looks like a coverage miss.
        # Like journal_alarm, we only consult the account data, never the aggregate.
        page = client._request("GET", "/posts/", params=[
            ("tournaments", slug), ("limit", 100), ("offset", offset), ("with_cp", "true"),
            *(("statuses", status) for status in ALL_STATUSES)]) or {}
        batch = page.get("results") or []
        for post in batch:
            questions.extend(MetaculusClient.questions_of(post))
        offset += len(batch)
        if not batch or not page.get("next"):
            return questions


def own_split(questions: list[dict[str, Any]], overlay: dict[int, dict[str, Any]],
              ) -> dict[str, Any]:
    """Coverage and per-type mean spot peer score of our own forecasts in one tournament."""
    by_type: dict[str, list[float]] = defaultdict(list)
    missed: list[int] = []
    revised: list[int] = []
    no_spot: list[int] = []
    for question in questions:
        qid = int(question["id"])
        ours = overlay.get(qid)
        if ours is None:
            # A group's later windows are listed long before they open: only a question
            # that has already closed without a forecast of ours is a miss.
            if (question.get("status") in ("closed", "resolved")
                    and not (question.get("my_forecasts") or {}).get("latest")):
                missed.append(qid)
            continue
        # Sync stops fetching a question at first resolution. The tournament listing
        # can later show a correction. Flag it without silently mixing two snapshots.
        if ours.get("status") in ("resolved", "annulled"):
            current = question.get("resolution")
            previous = ours.get("resolution_raw")
            if current is not None and previous is not None and str(current) != str(previous):
                revised.append(qid)
            if ours.get("status") == "resolved" and ours.get("spot_peer_score") is None:
                no_spot.append(qid)
        if ours.get("spot_peer_score") is not None:
            by_type[str(question.get("type"))].append(ours["spot_peer_score"])
    return {"questions": len(questions), "missed": len(missed), "missed_ids": missed,
            "revised_ids": revised, "no_spot_ids": no_spot,
            "by_type": {t: {"n": len(s), "mean": statistics.fmean(s), "sum": sum(s)}
                        for t, s in sorted(by_type.items())}}


def _timestamp(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else None
    except (TypeError, ValueError):
        return None


def board_basis(questions: list[dict[str, Any]], overlay: dict[int, dict[str, Any]],
                board: dict[str, Any], project: dict[str, Any]) -> str:
    """Explain gaps between the raw spot split and tournament scoring.

    Metaculus scoring/utils.py filters both timestamps in retrieve_question_scores,
    then applies question weights in generate_entries_from_scores. The overlay can
    lag corrections and cannot identify archived scores, so keep the original split.
    """
    field = {"spot_peer_tournament": "spot_peer_score",
             "peer_tournament": "peer_score"}.get(board.get("score_type"))
    cutoff = _timestamp(board.get("finalize_time") or project.get("close_date"))
    if not field or not cutoff:
        return ""
    late, incomplete, weighted, scores = [], [], [], []
    for question in questions:
        qid = int(question["id"])
        score = overlay.get(qid, {}).get(field)
        if score is None:
            continue
        close = _timestamp(question.get("scheduled_close_time"))
        settled = _timestamp(question.get("resolution_set_time"))
        weight = question.get("question_weight")
        if (close and close > cutoff) or (settled and settled > cutoff):
            late.append(f"{qid} ({score:+.2f})")
        elif (not close or not settled or not isinstance(weight, int | float)
              or not math.isfinite(weight)):
            incomplete.append(str(qid))
        else:
            scores.append(score * weight)
            if weight != 1:
                weighted.append(f"{qid} x {weight:g}")
    if field == "spot_peer_score" and not (late or incomplete or weighted):
        return ""
    parts = [f"  overlay estimate using {field} through {cutoff.isoformat()} "
             f"{sum(scores):+.2f} over {len(scores)} scored rows"]
    if field == "peer_score":
        parts.append("time-averaged board, type breakdown above uses spot scores")
    if late:
        parts.append("after cutoff (raw scores) " + ", ".join(late))
    if weighted:
        parts.append("weights " + ", ".join(weighted))
    if incomplete:
        parts.append("omitted for incomplete timing or weight " + ", ".join(incomplete))
    return " | ".join(parts)


def _line(row: dict[str, Any]) -> str:
    per_q = f"{row['per_q']:+.1f}/q" if row["per_q"] is not None else "n/a"
    prize = f"  ${row['prize']:,.0f}" if row.get("prize") else ""
    return (f"#{row['rank']} {row['username']}  {row['score']:+.1f} over {row['n']} "
            f"({per_q}){prize}")


def report(slug: str, name: str, board: dict[str, Any] | None, split: dict[str, Any]) -> str:
    out = [f"\n=== {slug} — {name} ==="]
    if board:
        me = board["me"]
        out.append(f"participants {board['participants']}  finalized={board['finalized']}  "
                   f"max coverage {board['max_coverage']}  prize line {board['prize_line']}")
        out.append("US:   " + (f"{_line(me)}  coverage {me['coverage']}" if me
                               else "not on this leaderboard"))
        out += [f"top:  {_line(r)}" for r in board["top"]]
        out += [f"base: {_line(r)}" for r in board["baselines"]]
    out.append(f"questions {split['questions']}  closed/resolved with no forecast found "
               f"{split['missed']}")
    for key, label in (("missed_ids", "no forecast found"),
                       ("revised_ids", "resolution differs from overlay"),
                       ("no_spot_ids", "resolved in overlay without spot score")):
        if ids := split.get(key):
            out.append(f"  {label} (question IDs) " + ", ".join(map(str, sorted(ids))))
    if board and board["me"]:
        count = sum(s["n"] for s in split["by_type"].values())
        total = sum(s["sum"] for s in split["by_type"].values())
        if count != board["me"]["n"] or abs(total - board["me"]["score"]) > 0.05:
            out.append(f"  CHECK: overlay {total:+.1f} over {count} differs from leaderboard"
                       " (check sync lag, revisions and scoring eligibility)")
    out += [f"  {qtype:16s} n={s['n']:3d}  mean {s['mean']:+6.1f}  sum {s['sum']:+8.1f}"
            for qtype, s in split["by_type"].items()]
    return "\n".join(out)


def project_key(project: dict[str, Any]) -> str:
    """The posts filter accepts an ID for a tournament without a slug."""
    return str(project.get("slug") or project["id"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--slugs", default="",
                        help="extra tournament slugs or IDs, separated by commas")
    parser.add_argument("--since-days", type=int, default=75)
    parser.add_argument("--overlay", type=Path, default=OVERLAY)
    args = parser.parse_args(argv)

    client = MetaculusClient()
    if not client.token:
        print("METACULUS_TOKEN not set", file=sys.stderr)
        return 1
    username = (client._request("GET", "/users/me/") or {}).get("username", "")
    projects = client.tournaments()
    chosen = recent_bot_tournaments(projects, datetime.now(UTC), args.since_days)
    asked = [s.strip() for s in args.slugs.split(",")]
    entered = bot_entries()
    for slug in asked + entered:
        if slug and not any(slug in (p.get("slug"), str(p["id"])) for p in chosen):
            try:  # not every project is in the public list (MiniBench waves are not)
                chosen.append(client._request("GET", f"/projects/tournaments/{slug}/"))
            except MetaculusError as exc:
                if slug in asked:  # a pre-entered round may not exist yet: say nothing
                    print(f"slug {slug!r} not found: {exc}")
    print(f"account {username!r}; {len(chosen)} tournament(s): "
          + ", ".join(map(project_key, chosen)))
    overlay = load_overlay(args.overlay)
    for project in chosen:
        slug, board = project_key(project), None
        try:
            boards = client._request("GET", f"/leaderboards/project/{project['id']}/") or {}
            raw = boards[0] if isinstance(boards, list) else boards
            if raw:
                board = summarize(raw, username)
            questions = tournament_questions(client, slug)
            split = own_split(questions, overlay)
        except MetaculusError as exc:
            print(f"\n=== {slug} === FAILED: {exc}")
            continue
        print(report(slug, str(project.get("name")), board, split))
        if note := board_basis(questions, overlay, raw, project):
            print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
