#!/usr/bin/env python3
"""Did our code draw a cliff, a spike or a gap that no research run put there?

A submitted number curve passes through several steps: samples, percentiles, the average of
the runs, the platform's rules. Each has bent a curve before: joining five points left a cliff
just past the 90th percentile (q47345, 81 points), and averaging percentiles moved peaks to
values no run expected (q45611). This compares each submitted curve with the plain average of
what its runs said. A shape the runs chose themselves is theirs and is not reported.

``tests/test_curve_shapes.py`` puts known shapes through the same comparison on every change;
``resolution-sync.yml`` runs this on the bot's latest forecasts.

Usage:
    python bench/curve_shapes.py [--days 2]      exit 1 when a curve was bent
"""

from __future__ import annotations

import argparse
import bisect
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from forecast_scaffold.core import (  # noqa: E402
    CDF_CAP_MARGIN,
    MAX_PMF_VALUE,
    SILENT_ESCAPE_MASS,
    _cap_pmf,
    _scale_location,
)

JOURNAL = ROOT / "bot" / "journal" / "forecasts.jsonl"
#: How many times more, or less, probability than intended a stretch may get.
LIMIT = 2.5


def bent(cdf: list[float], meant: list[float]) -> tuple[float, int]:
    """(worst ratio, slice where it starts) between a submitted CDF and the intended one, over
    stretches of 1% of the range that matter in either: at least a tenth of the tallest."""
    bins = len(cdf) - 1
    width = max(1, round(bins / 100))
    got = [cdf[i + width] - cdf[i] for i in range(bins - width + 1)]
    want = [meant[i + width] - meant[i] for i in range(bins - width + 1)]
    top = max(want)
    worst = (1.0, 0)
    for i, (g, w) in enumerate(zip(got, want, strict=True)):
        if max(g, w) >= 0.1 * top:
            # The platform's smallest and largest steps, and rounding, move thin slices a little.
            g, w = g + 0.02 * top, w + 0.02 * top
            worst = max(worst, (max(g / w, w / g), i))
    return worst


def meant_by_runs(row: dict[str, Any]) -> list[float]:
    """The average of the runs' own statements, read straight between their percentiles."""
    scaling = row["scaling"]
    bins = int(scaling.get("cdf_size") or 201) - 1
    runs = row["run_percentiles"]
    escapes = row.get("run_escapes") or [[None, None]] * len(runs)
    total = [0.0] * (bins + 1)
    for run, own in zip(runs, escapes, strict=True):
        below, above = (
            0.0 if all(e[side] is None for e in escapes)
            else SILENT_ESCAPE_MASS if value is None else float(value)
            for side, value in enumerate(own))
        points = sorted((_scale_location(float(v), scaling["range_min"], scaling["range_max"],
                                         scaling.get("zero_point")), float(k) / 100)
                        for k, v in run.items())
        xs = [0.0, *(x for x, _ in points), 1.0]
        ys = [0.0, *(y for _, y in points), 1.0]
        for i in range(bins + 1):
            k = min(max(bisect.bisect_right(xs, i / bins), 1), len(xs) - 1)
            step = xs[k] - xs[k - 1]
            share = ys[k - 1] + (ys[k] - ys[k - 1]) * ((i / bins - xs[k - 1]) / step if step else 1)
            total[i] += (below + share * max(0.0, 1 - below - above)) / len(runs)
    return within_cap(total)


def within_cap(cdf: list[float]) -> list[float]:
    """The curve the platform allows closest to ``cdf``: no bin above its per-bin cap, spread
    the way the builder spreads it. A spike narrower than a bin (q43601) is the runs' own."""
    steps = [b - a for a, b in zip(cdf, cdf[1:], strict=False)]
    cap = min(1.0, MAX_PMF_VALUE * (200.0 / len(steps))) * CDF_CAP_MARGIN  # as the builder
    steps = _cap_pmf(steps, cap, sum(steps))
    out = [cdf[0]]
    for step in steps:
        out.append(out[-1] + step)
    return out


def check(row: dict[str, Any]) -> str | None:
    """What is wrong with a journal row's curve, or None."""
    runs = row.get("run_percentiles") or []
    if not row.get("submitted_cdf") or not row.get("scaling") or len(runs) < 2:
        return None
    if joined := sum(len(run) <= 5 for run in runs):
        return f"{joined} of {len(runs)} runs gave five points, so code joined them up"
    ratio, where = bent(row["submitted_cdf"], meant_by_runs(row))
    if ratio <= LIMIT:
        return None
    share = where / (len(row["submitted_cdf"]) - 1)
    return f"{ratio:.1f}x off what the runs said, {share:.0%} of the way along the range"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--journal", type=Path, default=JOURNAL)
    parser.add_argument("--days", type=float, default=2)
    args = parser.parse_args(argv)
    since = (datetime.now(UTC) - timedelta(days=args.days)).isoformat()
    seen = found = 0
    for line in args.journal.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if (row.get("forecast_at") or "") < since or not row.get("submitted_cdf"):
            continue
        seen += 1
        if problem := check(row):
            found += 1
            print(f"- {(row.get('source') or {}).get('url')}: {problem}")
    print(f"{seen} number curves in the last {args.days:g} days, {found} bent by our code")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
