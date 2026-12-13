"""Reproduce the December review from existing live rows. No API or model calls.

Run python bench/analysis/astra_dec_2026.py with bdf8148 in the local Git history
and its journal traces in the checkout. Replays are exploratory, not forecasts.
"""

import argparse
import json
import math
import random
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import fmean, median

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from bench.analysis.minibench_numeric_tails import (
    bucket_index,
    open_bounds_of,
    platform_score,
    raw_location,
)
from bench.analysis.phase_pools import build, continuous_arms, pooled_escapes
from forecast_scaffold.core import validate_cdf

SNAPSHOT = "bdf81484d21777e32f1bc5fb0581bf200a47e8c5"
# Resolution fields in the Dec 12 list-forecasts log, run 48956492569.
REVISIONS = {46869: "above_upper_bound", 46877: 110488.0}
WAVES = [(46073, 46133), (46352, 46411), (46601, 46660), (46821, 46880), (47090, 47160)]


def snapshot(name):
    data = subprocess.check_output(
        ["git", "show", f"{SNAPSHOT}:bot/journal/{name}.jsonl"], cwd=ROOT
    )
    return list(map(json.loads, data.splitlines()))


def compare_export(path):
    """Accept either an Actions job log or gh run view --log output."""
    exported = {}
    with path.open(encoding="utf-8-sig") as log:
        for line in log:
            if "FORECAST {" in line:
                row = json.loads(line.split("FORECAST ", 1)[1])
                if row.get("resolution") is not None:
                    exported[int(row["question_id"])] = row["resolution"]
    matched = [i for i in overlay if spot(i) is not None and i in exported]
    changed = [i for i in matched if str(overlay[i]["resolution_raw"]) != str(exported[i])]
    print("matched spot rows", len(matched), "resolution differences", sorted(changed))


def cohort(i):
    # Inferred from contiguous launch batches, dates and group posts. Fall is residual.
    if i != 46132:
        for j, (a, b) in enumerate(WAVES, 1):
            if a <= i <= b:
                return f"M{j}"
    if len(history[i]) > 1 or i in {46198, 46214, 46709}:
        return "Pulse"
    return "Fall proxy"


def calls(row):
    trace = json.loads((ROOT / "bot/journal" / row["trace_path"]).read_text("utf-8"))
    return sorted(
        (c for c in trace["calls"] if c["stage"] == "angle_research" and c["ok"]),
        key=lambda c: c["run_index"],
    )


def location(i, value):
    if value == "below_lower_bound":
        return -1
    if value == "above_upper_bound":
        return 2
    return raw_location(value, last[i]["scaling"])


def score(i, cdf, value):
    return platform_score(cdf, location(i, value), open_bounds_of(last[i]["scaling"]))


def pit_band(i, value):
    # Randomized PIT conditional on the observed bucket, including either escape.
    cdf = last[i]["submitted_cdf"]
    k = bucket_index(location(i, value), len(cdf) - 1)
    bounds = [0.0, *cdf, 1.0]
    return bounds[k], bounds[k + 1]


def outside(band, cut):
    a, b = band
    return 1 - max(0, min(b, 1 - cut) - max(a, cut)) / (b - a)


def estimate(label, pairs, cluster):
    # Resample whole blocks and retain question weights within each draw.
    blocks = defaultdict(list)
    for i, delta in pairs.items():
        blocks[cluster(i)].append(delta)
    units = [(sum(vals), len(vals)) for vals in blocks.values()]
    rng = random.Random(20261213)
    draws = []
    for _ in range(10000):
        sample = rng.choices(units, k=len(units))
        draws.append(sum(x for x, _n in sample) / sum(n for _x, n in sample))
    draws.sort()
    print(
        f"{label}: {len(pairs)} q, {len(units)} blocks, {fmean(pairs.values()):+.4f}"
        f" [{draws[500]:+.4f}, {draws[9499]:+.4f}], positive {sum(x > 0 for x in pairs.values())}"
    )


def week(i):
    return datetime.fromisoformat(history[i][0]["forecast_at"]).strftime("%G-%V")


def version(row):
    return row["scaffold_version"]


def spot(i):
    return overlay[i]["spot_peer_score"]


def kind(i):
    return overlay[i]["question_type"]


def describe(label, ids):
    resolved = [i for i in ids if i in scored]
    if not resolved:
        print(label, len(ids), "none scored")
        return
    print(
        label,
        len(ids),
        "scored",
        len(resolved),
        "sum",
        round(sum(map(spot, resolved)), 2),
        "mean",
        round(fmean(map(spot, resolved)), 2),
        "by type (n,mean)",
        {
            t: (len(a), round(fmean(a), 2))
            for t in sorted(set(map(kind, resolved)))
            if (a := [spot(i) for i in resolved if kind(i) == t])
        },
    )


def depth(rows):
    runs = [c for r in rows for c in calls(r)]
    print(
        "rows",
        len(rows),
        "cost mean/median",
        round(fmean(r["cost_usd"] for r in rows), 3),
        round(median(r["cost_usd"] for r in rows), 3),
        "successful runs",
        len(runs),
        "median seconds/sources",
        median(c["seconds"] for c in runs),
        median(len(c["sources"]) for c in runs),
        "repairs",
        sum(bool(c.get("validation_errors_first_attempt")) for c in runs),
    )
    for key in ("web_search", "num_turns", "output", "fetch_raw", "fetch_raw_failed"):
        values = [c.get("usage", {}).get(key, 0) for c in runs]
        print(key, "median/sum/nonzero", median(values), sum(values), sum(v > 0 for v in values))
    print(
        "all runs zero recorded searches",
        sum(all(c.get("usage", {}).get("web_search") == 0 for c in calls(r)) for r in rows),
    )
    print("any raw success", sum(any(c["usage"].get("fetch_raw") for c in calls(r)) for r in rows))


def calibration(ids):
    raw = [overlay[i]["pit"] for i in ids if overlay[i]["pit"] is not None]
    print(
        "PIT", len(ids), "non-null", len(raw), "naive tails", sum(p < 0.1 or p > 0.9 for p in raw)
    )
    for cut in (0.1, 0.25):
        estimate(
            f"outside {cut}",
            {i: outside(pit_band(i, overlay[i]["outcome"]), cut) for i in ids},
            week,
        )


def continuous_comparison(ids, revisions):
    # Same inputs for both arms. Member CDFs retain each member's own tail declarations.
    mixture, pool, vs_final, wider = {}, {}, {}, {}
    for i in ids:
        row = last[i]
        if "pool_phase1" not in row:
            continue
        q = continuous_arms(row)["phase1"]
        members = [
            build(p, row["scaling"], *e)
            for p, e in zip(row["run_percentiles"], row["run_escapes"], strict=True)
        ]
        mix = [fmean(col) for col in zip(*members, strict=True)]
        sc = row["scaling"]
        assert not validate_cdf(
            mix, lower_open=sc["lower_open"], upper_open=sc["upper_open"], cdf_size=len(q)
        )
        y = revisions.get(i, overlay[i]["outcome"])
        sq = score(i, q, y)
        mixture[i] = score(i, mix, y) - sq
        pool[i] = sq - fmean(score(i, c, y) for c in members)
        vs_final[i] = sq - score(i, row["submitted_cdf"], y)
        # Earlier review's 1.3x width diagnostic. Keep the pool if it would break bounds.
        p = row["pool_phase1"]
        expanded = {k: p["50"] + 1.3 * (v - p["50"]) for k, v in p.items()}
        candidate = build(expanded, sc, *pooled_escapes(row["run_escapes"]))
        if candidate is not None:
            wider[i] = score(i, candidate, y) - sq
        if i in {46843, 46865, 46573, 46575, 46569, 46723, 46883, 46869, 46877}:
            print(
                "case",
                i,
                "pool minus sent / mixture minus pool",
                round(vs_final[i], 2),
                round(mixture[i], 2),
            )
    estimate("quantile pool vs mean member score", pool, week)
    estimate(
        "pool vs mean member excluding unit errors",
        {i: v for i, v in pool.items() if i not in {46189, 46752}},
        week,
    )
    estimate(
        "quantile pool vs sent (supervised only)",
        {i: v for i, v in vs_final.items() if last[i].get("supervisor")},
        week,
    )
    estimate("CDF mean vs quantile pool", mixture, week)
    print(
        "by group",
        {
            w: (len(a), round(fmean(a), 2))
            for w in sorted(set(map(cohort, mixture)))
            if (a := [v for i, v in mixture.items() if cohort(i) == w])
        },
    )
    print("largest absolute", sorted(mixture.items(), key=lambda p: -abs(p[1]))[:5])
    estimate("without Spain", {i: v for i, v in mixture.items() if i != 46843}, week)
    estimate(
        "without mixed units", {i: v for i, v in mixture.items() if i not in {46189, 46752}}, week
    )
    estimate(f"1.3x width ({len(wider)} feasible)", {i: wider.get(i, 0) for i in mixture}, week)


def binary_comparison(ids):
    def lp(i, p):
        return math.log(p if overlay[i]["outcome"] else 1 - p)

    for a, b in ((0, 0.1), (0.1, 0.25), (0.25, 0.75), (0.75, 0.9), (0.9, 1)):
        group = [i for i in ids if a <= last[i]["probability"] < b]
        if group:
            print(
                "binary",
                a,
                b,
                len(group),
                fmean(last[i]["probability"] for i in group),
                sum(overlay[i]["outcome"] for i in group),
            )
    print("Brier", fmean((last[i]["probability"] - overlay[i]["outcome"]) ** 2 for i in ids))
    estimate(
        "geo vs mean member score",
        {
            i: 100 * (lp(i, last[i]["pool_phase1"]) - fmean(lp(i, p) for p in last[i]["raw_draws"]))
            for i in ids
        },
        week,
    )
    estimate(
        "geo vs sent (supervised only)",
        {
            i: 100 * (lp(i, last[i]["pool_phase1"]) - lp(i, last[i]["probability"]))
            for i in ids
            if last[i].get("supervisor")
        },
        week,
    )
    estimate(
        "arithmetic vs geo",
        {
            i: 100 * (lp(i, fmean(last[i]["raw_draws"])) - lp(i, last[i]["pool_phase1"]))
            for i in ids
        },
        week,
    )


def within_question(ids):
    more_search, more_sources = {}, {}
    for i in ids:
        row = last[i]
        runs = calls(row)
        if len(runs) < 2 or any(c.get("validation_errors_first_attempt") for c in runs):
            continue
        y = overlay[i]["outcome"]
        scores = []
        for c in runs:
            est = c["estimate"]
            if kind(i) == "binary":
                scores.append(100 * math.log(est if y else 1 - est))
            elif kind(i) == "multiple_choice":
                scores.append(100 * math.log(max(0.001, est[y])))
            else:
                cdf = build(
                    est["percentiles"],
                    row["scaling"],
                    est.get("p_below_lower"),
                    est.get("p_above_upper"),
                )
                scores.append(score(i, cdf, y))
        for d, values in (
            (more_search, [c.get("usage", {}).get("web_search") for c in runs]),
            (more_sources, [len(c["sources"]) for c in runs]),
        ):
            if None in values or min(values) == max(values):
                continue
            high = fmean(s for s, v in zip(scores, values, strict=True) if v == max(values))
            low = fmean(s for s, v in zip(scores, values, strict=True) if v == min(values))
            d[i] = high - low
    estimate("most vs fewest searches", more_search, week)
    estimate("most vs fewest listed sources", more_sources, week)


def unit_screen(ids):
    rows = [last[i] for i in ids if last[i].get("run_percentiles")]
    print("pooled numeric rows", len(rows), Counter(map(version, rows)))
    for row in rows:
        pcts = row["run_percentiles"]
        widths = [p["90"] - p["10"] for p in pcts]
        if max(widths) > 10 * min(widths):
            print("check units", row["id"], widths, [p["50"] for p in pcts])


def timing():
    pulse = [i for i in scored if cohort(i) == "Pulse"]
    print(
        "Pulse costs",
        sum(len(history[i]) for i in pulse),
        sum(r["cost_usd"] for i in pulse for r in history[i]),
        sum(r["cost_usd"] for i in pulse for r in history[i][1:]),
    )
    first, penultimate = {}, {}
    for i in pulse:
        scores = [score(i, r["submitted_cdf"], overlay[i]["outcome"]) for r in history[i]]
        if abs(scores[-1] - overlay[i]["spot_baseline_score"]) > 0.01:
            print("unmatched baseline", i, scores[-1], overlay[i]["spot_baseline_score"])
            continue
        first[i] = scores[-1] - scores[0]
        penultimate[i] = scores[-1] - scores[-2]

    def post(i):
        return overlay[i]["post_id"]

    estimate("last vs first", first, post)
    estimate(
        "last vs first without two largest gains",
        dict(sorted(first.items(), key=lambda p: p[1])[:-2]),
        post,
    )
    estimate("last vs penultimate", penultimate, post)
    estimate("last vs first by close day", first, lambda i: overlay[i]["close_time"][:10])
    estimate(
        "last vs penultimate by close day", penultimate, lambda i: overlay[i]["close_time"][:10]
    )
    print("by close date", Counter(overlay[i]["close_time"][:10] for i in first))
    short = [i for i in recent if cohort(i) != "Pulse" and i in overlay]
    leads = {
        i: (
            datetime.fromisoformat(overlay[i]["close_time"])
            - datetime.fromisoformat(last[i]["forecast_at"])
        ).total_seconds()
        / 60
        for i in short
    }
    print(
        "short-window minutes to close",
        len(leads),
        median(leads.values()),
        sorted(leads.items(), key=lambda p: p[1])[:3],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-log", type=Path, help="optional 48956492569 job log, UTF-8")
    args = parser.parse_args()
    history = defaultdict(list)
    forecasts, resolutions = snapshot("forecasts"), snapshot("resolutions")
    for row in forecasts:
        if not row.get("dry_run") and row["source"]["platform"] == "metaculus":
            history[int(row["source"]["question_id"])].append(row)
    for rows in history.values():
        rows.sort(key=lambda r: r["forecast_at"])
    last = {i: rows[-1] for i, rows in history.items()}
    overlay = {r["question_id"]: r for r in resolutions}
    if args.list_log:
        compare_export(args.list_log)
    recent = [i for i in history if history[i][0]["forecast_at"] >= "2026-09-28"]
    scored = {i for i in recent if i in overlay and spot(i) is not None}
    assert all(last[i]["id"] == overlay[i]["record_id"] for i in scored)
    print(
        "forecasts, unique, overlay lines, unique, status, spot",
        len(forecasts),
        len(last),
        len(resolutions),
        len(overlay),
        Counter(r["status"] for r in overlay.values()),
        sum(spot(i) is not None for i in overlay),
    )
    describe("all recent", recent)
    unit_screen(recent)
    for w in sorted(set(map(cohort, recent))):
        describe(w, [i for i in recent if cohort(i) == w])
    for ver in ("0.5.0", "0.6.0"):
        group = [i for i in recent if version(last[i]) == ver]
        describe(ver, group)
        describe("excluding Pulse", [i for i in group if cohort(i) != "Pulse"])
        primary = [
            r
            for i in recent
            for r in history[i]
            if version(r) == ver and r["provider"] == "subscription"
        ]
        depth(primary)
        if ver == "0.6.0":
            depth([r for r in primary if r.get("run_percentiles")])
    for provider in ("subscription", "openrouter"):
        group = [i for i in recent if last[i]["provider"] == provider]
        describe(provider, group)
        if provider == "openrouter":
            depth([r for i in recent for r in history[i] if r["provider"] == provider])
    nums = [i for i in sorted(scored) if kind(i) in {"numeric", "discrete"}]
    print(
        "baseline discrepancies",
        [
            i
            for i in nums
            if abs(
                score(i, last[i]["submitted_cdf"], overlay[i]["outcome"])
                - overlay[i]["spot_baseline_score"]
            )
            > 0.01
        ],
    )
    calibration(nums)
    # Short windows only for the following paired diagnostics. Omit disputed rows.
    clean = [
        i for i in sorted(scored) if cohort(i) != "Pulse" and i not in REVISIONS and i != 46616
    ]
    sample = [i for i in nums if i in clean]
    calibration(sample)
    for qtype in ("numeric", "discrete"):
        calibration([i for i in sample if kind(i) == qtype])
    continuous_comparison(sample, {})
    continuous_comparison(sorted(sample + list(REVISIONS)), REVISIONS)
    binary_comparison([i for i in clean if kind(i) == "binary"])
    within_question(clean)
    timing()
