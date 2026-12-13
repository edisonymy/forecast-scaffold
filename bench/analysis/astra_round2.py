"""Reproduce the round-two review offline from the pinned journal and public metadata.

Run python bench/analysis/astra_round2.py in a clone with the snapshot commit.
With a shallow clone, pass --journal-dir pointing to that commit's bot/journal.
Optionally pass --account-log, a local UTF-8 Actions log from the listed run.
Reads only the account's forecast values and verdicts from those lines.

The adjacent JSON holds project membership from /api/posts/?tournaments=<name>
(open, upcoming, closed and resolved, with_cp=false), /api/leaderboards/project/<id>/
primary rows and the six changed outcomes in the account export. The overlay close
times agree with actual_close_time on every joined ID. Only earlier spot times and
dates beyond the board cutoff need storing. No calendar is inferred from ID order.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from statistics import fmean, median
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from bench.analysis.minibench_numeric_tails import (
    bucket_index,
    cdf_at,
    open_bounds_of,
    platform_score,
    raw_location,
)
from bench.analysis.phase_pools import build

SNAPSHOT = json.loads(Path(__file__).with_name("astra_round2_snapshot.json").read_text("utf-8"))
PROJECTS = {int(k): v for k, v in SNAPSHOT["projects"].items()}
WAVES = [33129, 33132, 33135, 33169, 33204]
FALL, PULSE, ANIMAL = 33121, 33131, 33016
REVISED = {int(k) for k in SNAPSHOT["corrected_verdicts"]}
SEED = 20261213


def pinned(path, directory):
    if directory is None:
        ref = f"{SNAPSHOT['journal_commit']}:bot/journal/{path}"
        return subprocess.check_output(["git", "show", ref], cwd=ROOT)
    return (directory / path).read_bytes()


def journal_rows(name, directory=None):
    data = pinned(f"{name}.jsonl", directory)
    return [json.loads(line) for line in data.splitlines() if line.strip()]


def history_of(records):
    by_id = defaultdict(list)
    for row in records:
        source = row.get("source") or {}
        if not row.get("dry_run") and source.get("platform") == "metaculus":
            by_id[int(source["question_id"])].append(row)
    for rows in by_id.values():
        rows.sort(key=when)
    return dict(by_id)


def when(row):
    return datetime.fromisoformat(row["forecast_at"])


def at_spot(rows, close, spot=None):
    # Pre-POST times are candidate times. A score match is a separate check.
    stop = min(datetime.fromisoformat(t) for t in (close, spot) if t)
    return [r for r in rows if when(r) <= stop]


def account_check(path, history, overlay):
    account = {}
    with path.open(encoding="utf-8-sig") as log:
        for line in log:
            if "FORECAST {" in line:
                row = json.loads(line.split("FORECAST ", 1)[1])
                account[int(row["question_id"])] = row
    matched, changes, comparable, different = 0, {}, 0, []
    for i in sorted(history.keys() & account.keys()):
        prev = overlay.get(i, {})
        outcome = account[i]["resolution"]
        if prev.get("spot_peer_score") is not None and outcome is not None:
            matched += 1
            if str(prev["resolution_raw"]) != str(outcome):
                changes[str(i)] = outcome
        old = history[i][-1]
        values = old.get("submitted_cdf") or old.get("probabilities")
        if old.get("probability") is not None:
            values = [1 - old["probability"], old["probability"]]
        actual = account[i]["my_forecast"]["forecast_values"]
        if actual and values:
            comparable += 1
            if len(actual) != len(values) or any(
                abs(x - y) > 1e-7 for x, y in zip(actual, values, strict=True)
            ):
                different.append(i)
    print(
        "account",
        len(account),
        "only in account",
        len(account.keys() - history.keys()),
        "only in journal",
        sorted(history.keys() - account.keys()),
    )
    print("verdict pairs", matched, "changed", changes)
    print("vector pairs", comparable, "different", different)
    if changes != SNAPSHOT["corrected_verdicts"]:
        raise ValueError("The export does not reproduce the pinned verdict differences")


def interval(pairs, block, draws=10_000):
    """Question-weighted mean and central 90% interval resampling entire clusters."""
    grouped = defaultdict(list)
    for i, delta in sorted(pairs.items()):
        grouped[block(i)].append(delta)
    units = [(sum(values), len(values)) for values in grouped.values()]
    rng = random.Random(SEED)
    samples = []
    for _ in range(draws):
        selection = rng.choices(units, k=len(units))
        samples.append(sum(total for total, _ in selection) / sum(n for _, n in selection))
    samples.sort()
    return fmean(pairs.values()), samples[draws // 20], samples[-1 - draws // 20], len(units)


def report(label, pairs, block):
    if len({block(i) for i in pairs}) < 5:
        print(
            f"{label}: n={len(pairs)}, {fmean(pairs.values()):+.4f} (too few blocks for interval)"
        )
        return
    avg, lo, hi, blocks = interval(pairs, block)
    print(f"{label}: n={len(pairs)}, blocks={blocks}, {avg:+.4f} [{lo:+.4f}, {hi:+.4f}]")


def score_band(row, outcome, cdf=None):
    """The baseline log score and PIT interval for the entire realized bucket."""
    scaling = row["scaling"]
    if cdf is None:
        cdf = row["submitted_cdf"]
    if outcome in ("above_upper_bound", "below_lower_bound"):
        u = 2 if outcome == "above_upper_bound" else -1
    else:
        u = raw_location(outcome, scaling)
    k = bucket_index(u, len(cdf) - 1)
    edges = [0.0, *cdf, 1.0]
    score = platform_score(cdf, u, open_bounds_of(scaling))
    return score, (edges[k], edges[k + 1])


def tails(band, cut=0.1):
    """Expected tail membership under a uniform draw within the realized bucket."""
    a, b = band
    if not 0 <= a < b <= 1 or not 0 <= cut <= 0.5:
        raise ValueError("Expected a nonempty probability band and nonoverlapping tails")
    return (max(0, min(b, cut) - a) + max(0, b - max(a, 1 - cut))) / (b - a)


def reconcile(overlay):
    for pid in [*WAVES, FALL, PULSE]:
        p = PROJECTS[pid]
        scores = {
            i: overlay[i]["spot_peer_score"]
            for i in p["question_ids"]
            if overlay.get(i, {}).get("spot_peer_score") is not None
        }
        late = {
            int(k)
            for field in ("late_resolution_set", "late_scheduled_close")
            for k in p[field]
            if datetime.fromisoformat(p[field][k]) > datetime.fromisoformat(p["cutoff"])
        }
        eligible = [v for i, v in scores.items() if i not in late]
        board = p["bot"]
        print(
            f"{p['name']}: raw {sum(scores.values()):.6f}/{len(scores)}, "
            f"eligible {sum(eligible):.6f}/{len(eligible)}, "
            f"board {board['score']:.6f}/{board['contribution_count']}, "
            f"residual {board['score'] - sum(eligible):+.6f}, late {sorted(late)}"
        )
    for subset in [WAVES[:2], WAVES[2:4], WAVES[:4], WAVES[2:], WAVES]:
        for who in ("bot", "opus_agent"):
            entries = [PROJECTS[i][who] for i in subset]
            n = sum(e["contribution_count"] for e in entries)
            print(subset, who, n, round(sum(e["score"] for e in entries) / n, 4))


def pulse(history, overlay):
    p = PROJECTS[PULSE]
    first, previous, days, posts = {}, {}, {}, {}
    horizons = {h: {} for h in (24, 48, 96)}
    costs, ages = defaultdict(list), defaultdict(list)
    matched_updates = []
    count = 0
    total = extra = 0.0
    for i in p["question_ids"]:
        if i not in history:
            continue
        row, path = overlay[i], history[i]
        spot = p["spots_before_close"].get(str(i))
        usable = at_spot(path, row["close_time"], spot)
        after = path[len(usable) :]
        if after:
            print("after spot", i, len(after), round(sum(r["cost_usd"] for r in after), 4))
        if row["spot_peer_score"] is None:
            continue
        count += len(path)
        total += sum(r["cost_usd"] for r in path)
        extra += sum(r["cost_usd"] for r in path[1:])
        values = [score_band(r, row["outcome"])[0] for r in usable]
        baseline = row["spot_baseline_score"]
        if len(values) < 2 or baseline is None or abs(values[-1] - baseline) > 0.01:
            print("unmatched", i, baseline, values[-1:] or None)
            continue
        first[i] = values[-1] - values[0]
        previous[i] = values[-1] - values[-2]
        matched_updates.extend(r["cost_usd"] for r in usable[1:])
        days[i] = (spot or row["close_time"])[:10]
        posts[i] = row["post_id"]
        stop = datetime.fromisoformat(spot or row["close_time"])
        hours = [(stop - when(r)).total_seconds() / 3600 for r in usable]
        for k in (0, -2, -1):
            ages[k].append(hours[k])
        for h, deltas in horizons.items():
            candidates = [k for k, remaining in enumerate(hours) if remaining >= h]
            if candidates:
                k = candidates[-1]
                deltas[i] = values[-1] - values[k]
                costs[h].extend(r["cost_usd"] for r in usable[k + 1 :])
    print("Pulse scored histories", count, "cost", round(total, 4), "after first", round(extra, 4))
    print("matched pre-spot updates", len(matched_updates), round(sum(matched_updates), 4))
    print("median hours before scoring", {k: round(median(v), 2) for k, v in ages.items()})
    for h, deltas in horizons.items():
        report(f"spot vs last available {h}h before, by post", deltas, posts.get)
        print("additional records", len(costs[h]), "cost", round(sum(costs[h]), 2))
    for name, deltas in [("first", first), ("previous", previous)]:
        print(
            name, "better", sum(x > 0 for x in deltas.values()), "median", median(deltas.values())
        )
        report(f"spot vs {name}, by post", deltas, posts.get)
        report(f"spot vs {name}, by scoring date", deltas, days.get)
    trimmed = dict(sorted(first.items(), key=lambda item: item[1])[:-2])
    report("spot vs first, remove two largest gains", trimmed, posts.get)
    for name, deltas in [("first", first), ("previous", previous)]:
        means = [fmean(v for i, v in deltas.items() if posts[i] != p) for p in set(posts.values())]
        print("leave one post out vs", name, round(min(means), 2), round(max(means), 2))
    for post_id in sorted(set(posts.values())):
        ids = [i for i in first if posts[i] == post_id]
        print(
            "post",
            post_id,
            "n",
            len(ids),
            "mean vs first",
            round(fmean(first[i] for i in ids), 2),
            "vs previous",
            round(fmean(previous[i] for i in ids), 2),
        )


def undeclared_tails(clean, latest, overlay, week):
    """Offline sensitivity to the inherited open-bound anchors, holding endpoints fixed."""
    differences, both, positions = {}, {}, []
    for i in clean:
        r = latest[i]
        scale, pcts = r["scaling"], r["percentiles"]
        if not open_bounds_of(scale) or any(
            r.get(k) is not None for k in ("p_below_lower", "p_above_upper")
        ):
            continue
        actual = r["submitted_cdf"]
        if build(pcts, scale, None, None) != actual:
            raise ValueError(f"Production CDF did not reproduce for {i}")
        # A specified zero invokes conditional quantiles. Existing platform minima
        # still apply. Do not change any forecasts with a stated escape probability.
        trial = build(
            pcts, scale, 0 if scale["lower_open"] else None, 0 if scale["upper_open"] else None
        )
        if trial is None or any(abs(trial[k] - actual[k]) > 1e-9 for k in (0, -1)):
            raise ValueError(f"Invalid comparison for {i}")
        outcome = overlay[i]["outcome"]
        old_score, band = score_band(r, outcome)
        differences[i] = score_band(r, outcome, trial)[0] - old_score
        if open_bounds_of(scale) == 2:
            both[i] = differences[i]
            # Linear interpolation only for the descriptive percentile display.
            # All score calculations use the realized bucket, including ties.
            positions.append([cdf_at(actual, raw_location(pcts[q], scale)) for q in ("10", "90")])
        if i == 47145:
            print(i, "actual band", band, "score delta", round(differences[i], 3))
    print("both open, median CDF at p10 and p90", [median(x) for x in zip(*positions, strict=True)])
    print(
        "better", sum(d > 0 for d in differences.values()), "median", median(differences.values())
    )
    report("explicit zero vs actual", differences, week)
    report("both bounds open", both, week)


def cited_sources(calls):
    """Count literal shared citations and successful tool calls, not verified reads."""
    urls = [{u for u in c["sources"] if u.startswith(("https://", "http://"))} for c in calls]
    hosts = [
        {urlsplit(u).hostname.removeprefix("www.") for u in group if urlsplit(u).hostname}
        for group in urls
    ]
    hits = sum(bool(c["usage"].get("fetch_raw")) for c in calls)
    return hits, bool(set.intersection(*urls)), bool(set.intersection(*hosts))


def research_reach(rows, directory):
    raw = Counter()
    same_url = same_host = 0
    for row in rows:
        trace = json.loads(pinned(row["trace_path"], directory))
        calls = [c for c in trace["calls"] if c["ok"] and "research" in c["stage"]]
        if trace["record_id"] != row["id"] or len(calls) != 3:
            raise ValueError(f"Unexpected research slots for {row['id']}")
        n, url, host = cited_sources(calls)
        raw[n] += 1
        same_url += url
        same_host += host
    print(
        "questions by runs with raw success",
        sorted(raw.items()),
        "total runs with success",
        sum(k * v for k, v in raw.items()),
        "of",
        3 * raw.total(),
        "all three cite a common source string",
        same_url,
        "host",
        same_host,
    )


def short_windows(history, overlay, directory=None):
    latest = {i: rows[-1] for i, rows in history.items()}
    ids = [
        i
        for pid in [*WAVES, FALL]
        for i in PROJECTS[pid]["question_ids"]
        if overlay.get(i, {}).get("spot_peer_score") is not None
    ]
    if len(set(ids)) != len(ids) or any(
        len(history[i]) != 1 or latest[i]["id"] != overlay[i]["record_id"] for i in ids
    ):
        raise ValueError("Short-window estimates require one matched forecast per scored ID")

    def week(i):
        return when(history[i][0]).strftime("%G-%V")

    for name, group in [("all", ids), ("new wave", PROJECTS[WAVES[-1]]["question_ids"])]:
        by_type = defaultdict(list)
        for i in group:
            if overlay[i]["spot_peer_score"] is not None:
                by_type[overlay[i]["question_type"]].append(overlay[i]["spot_peer_score"])
        for kind, values in by_type.items():
            print(name, kind, "n", len(values), "peer mean", round(fmean(values), 2))
    for key in ("scaffold_version", "provider"):
        for value in sorted({latest[i][key] for i in ids}):
            group = [i for i in ids if latest[i][key] == value]
            print(
                key,
                value,
                len(group),
                "mean peer",
                round(fmean(overlay[i]["spot_peer_score"] for i in group), 2),
                "mean cost",
                round(fmean(latest[i]["cost_usd"] for i in group), 4),
            )

    binary = [
        (latest[i]["probability"], overlay[i]["outcome"])
        for i in ids
        if overlay[i]["question_type"] == "binary" and i not in REVISED
    ]
    print("binary Brier", len(binary), fmean((p - y) ** 2 for p, y in binary))
    edges = [0, 0.10, 0.25, 0.75, 0.90, 1]
    for low, high in zip(edges, edges[1:], strict=False):
        band = [(p, y) for p, y in binary if low <= p < high]
        print(
            "band",
            low,
            high,
            "n",
            len(band),
            "YES",
            sum(y for p, y in band),
            "mean",
            fmean(p for p, y in band),
        )
    continuous = [i for i in ids if latest[i].get("submitted_cdf")]
    clean = [i for i in continuous if i not in REVISED]
    bands = {}
    for i in clean:
        result, bands[i] = score_band(latest[i], overlay[i]["outcome"])
        if abs(result - overlay[i]["spot_baseline_score"]) > 0.01:
            raise ValueError(f"Unmatched baseline for {i}")
    for label, group in [
        ("all stable verdicts", clean),
        ("numeric", [i for i in clean if overlay[i]["question_type"] == "numeric"]),
        ("discrete", [i for i in clean if overlay[i]["question_type"] == "discrete"]),
        ("0.5", [i for i in clean if latest[i]["scaffold_version"] == "0.5.0"]),
        ("0.6", [i for i in clean if latest[i]["scaffold_version"] == "0.6.0"]),
        ("Nov 30", [i for i in clean if i in PROJECTS[WAVES[-1]]["question_ids"]]),
    ]:
        for cut in (0.1, 0.25):
            shares = {i: tails(bands[i], cut) for i in group}
            report(f"{label} tails {cut}, by week", shares, week)
    undeclared_tails(clean, latest, overlay, week)
    # All three simultaneous research runs. Compare the actual distribution with
    # each member's own CDF including escape declarations. No retrospective search.
    paired, mixture, spread = {}, {}, {}
    for i in clean:
        r = latest[i]
        if r["scaffold_version"] != "0.6.0" or len(r.get("run_percentiles") or []) != 3:
            continue
        outcome = overlay[i]["outcome"]
        members = [
            build(p, r["scaling"], *e)
            for p, e in zip(r["run_percentiles"], r["run_escapes"], strict=True)
        ]
        if any(m is None for m in members):
            print("cannot reconstruct", i)
            continue
        scores = [score_band(r, outcome, cdf)[0] for cdf in members]
        shipped = score_band(r, outcome)[0]
        paired[i] = shipped - fmean(scores)
        mix = [fmean(column) for column in zip(*members, strict=True)]
        mixture[i] = score_band(r, outcome, mix)[0] - shipped
        # Same-system placebo: one run minus the other two. Size the proposed
        # experiment from within-question noise rather than variation across topics.
        spread[i] = fmean((1.5 * (s - fmean(scores))) ** 2 for s in scores)

    def date(i):
        return when(latest[i]).date()

    report("0.6 actual vs average member, by launch date", paired, date)
    report("0.6 CDF mixture vs actual, by launch date", mixture, date)
    research_reach([latest[i] for i in paired], directory)

    def required(variance, gain=3):
        return math.ceil(((1.645 + 0.842) / gain) ** 2 * variance)

    sizes = [required(fmean(v for i, v in spread.items() if i != held)) for held in spread]
    print(
        "within-question placebo SD",
        len(spread),
        round(math.sqrt(fmean(spread.values())), 3),
        "approx n for +3",
        required(fmean(spread.values())),
        "leave-one-out",
        min(sizes),
        max(sizes),
    )
    print(
        "largest variance share",
        max(spread, key=spread.get),
        max(spread.values()) / sum(spread.values()),
    )
    print("mean cost for three runs", fmean(latest[i]["cost_usd"] for i in spread))
    print("approx n for +1", required(fmean(spread.values()), 1))
    print(
        "Nov 30 stable numeric observations",
        sum(i in PROJECTS[WAVES[-1]]["question_ids"] for i in spread),
    )


def refresh_load(history, overlay):
    p = PROJECTS[ANIMAL]
    ids = [i for i in p["question_ids"] if i in history]
    print("Animal Futures initial", len(ids), sum(history[i][0]["cost_usd"] for i in ids))
    start = datetime.fromisoformat(p["start"])
    for key in ("forecasting_end", "cutoff"):
        end = datetime.fromisoformat(p[key])
        fractions = [
            (end - when(history[int(i)][0])) / (end - start) for i in p["late_scheduled_close"]
        ]
        print(
            key,
            "midpoint",
            start + (end - start) / 2,
            "long questions fraction left",
            min(fractions),
        )
    for hours in (48, 168):
        for group in (ids, [int(i) for i in p["late_scheduled_close"]]):
            count, cost = 0, 0
            for i in group:
                start = history[i][0]
                end = min(
                    datetime.fromisoformat(p["forecasting_end"]),
                    datetime.fromisoformat(overlay[i]["close_time"]),
                )
                n = max(0, (end - when(start)) // timedelta(hours=hours))
                count += n
                cost += start["cost_usd"] * n
            print("interval", hours, "IDs", len(group), "refreshes", count, "cost", round(cost, 2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal-dir", type=Path)
    parser.add_argument("--account-log", type=Path)
    args = parser.parse_args()
    history = history_of(journal_rows("forecasts", args.journal_dir))
    OVERLAY = {int(r["question_id"]): r for r in journal_rows("resolutions", args.journal_dir)}
    print(
        "journal", len(history), "latest statuses", Counter(r["status"] for r in OVERLAY.values())
    )
    if args.account_log:
        account_check(args.account_log, history, OVERLAY)
    reconcile(OVERLAY)
    pulse(history, OVERLAY)
    short_windows(history, OVERLAY, args.journal_dir)
    refresh_load(history, OVERLAY)
