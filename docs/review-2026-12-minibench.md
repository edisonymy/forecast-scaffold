# MiniBench misses, December 2026

A third pass, after [round 1](review-2026-12-astra.md) and [round 2](review-2026-12-astra-round2.md).
It covers 295 scored forecasts in the five waves from 5 October to 30 November, and 84 scored
v0.6 forecasts across MiniBench and Fall. Scores are spot peer points.

## What was found

**1. Most live runs never opened an original source.** 685 of 1,233 v0.6 research runs on Opus 5.5
(56%) made no `fetch_raw` call. Scored questions split like this:

| v0.6 scored questions | at least one run read a source | none did | gap (CI90) |
|---|---|---|---|
| all | +29.9 (n=23) | +12.7 (n=61) | +17 [+7, +29] |
| binary | +38.2 (n=7) | +9.7 (n=27) | +28 [+13, +45] |
| numeric and discrete | +18.7 (n=14) | +14.7 (n=23) | +4 [-9, +18] |

This is a correlation on small samples: questions with an obvious data source may simply be
easier for us. Opus 5.6 at `high` read at least one in 30 of 30 test runs, so the model switch
(#66) addresses it without a prompt rule or quota.

**2. Runs could not calculate** (since #68 they can: they have a shell). The clearest case is the 30 November wave's worst miss, 46887 (flu
vaccine uptake, -89.0; the crowd scored +2.7). Our runs had the right published values and a
median near 69.7. They compared two earlier seasons by eye. The wave's winner, takeoff.watch, says
in its public comment that it computed the same ratio over four seasons and simulated a
publicity effect: median 69.9, 80% interval 69.55 to 70.3. The answer was 70.3. Its comment on an
open question (47046) describes the same habit. Two comments show how it works, not how much the
calculation is worth.

**3. Some misses were not faults.** On 46902 (funding lapse, -29.5) the outcome turned on a bill
being signed about an hour after the noon cutoff. The crowd did badly too (baseline -88.9,
ours -127.6).

## Tested and rejected

- **A minimum probability outside open bounds.** The two worst scores in the period (46583, -147.0;
  46609, -141.5) each had 0.1% on the side that happened, because no escape was declared. Over all
  468 scored continuous forecasts a 1% floor gains +1.6 per question. Six of the eight such misses
  predate the v0.4.23 fix. Since then the gain is +0.3 per question, CI90 [-110, +459] in total over
  390 forecasts, and rests on two questions. On v0.6 it loses 0.3. Not adopted.
- **PDF reading.** Two of 1,233 runs reported a PDF they could not read. Not worth building.

## Limits of the data

Metaculus's API returns empty crowd forecasts and scores for closed questions, and refuses other
bots' comments. Both are visible on the question page in a signed-in browser, which is where the
crowd scores and comments above were read. They are for review only and never reach a forecasting run.
