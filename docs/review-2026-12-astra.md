# December 2026 review of the tournament forecaster

**13 December · Decision for the next cycle** · Keep three independent research runs, high effort, the current pools and Market Pulse refreshes. Fix what we can measure about the scored forecast first. Then test whether each run can retrieve and use the right series, unit and release date. I found no case for forcing wider intervals, adding a supervisor or changing models now.

The most actionable finding is in the feedback loop. **Six of 895 matched spot-scored questions have a different outcome in the December 12 platform export than in our journal.** On one November question that changes our reconstructed baseline by 233 points. The strongest paired forecasting result is in Market Pulse, where the last forecast beat the first by **19.4 points per question** on 32 reproducible cases. Both findings make the identity and timing of the scored submission important.

This branch adds a read-only [standings diagnostic](../bench/standing.py), [tests](../tests/test_standing.py) and an [offline replay](../bench/analysis/astra_dec_2026.py). It leaves production, the journal and the skill unchanged. No paid tests or submissions.

## What we know about the gap

These are the December 12 leaderboard entries from the [Fall and Pulse job](https://github.com/edisonymy/forecast-scaffold/actions/runs/48956492569) and the [two finalized MiniBench waves](https://github.com/edisonymy/forecast-scaffold/actions/runs/48956234718), cross-checked against [the weekly log](https://github.com/edisonymy/forecast-scaffold/issues/42). The last three columns give spot peer points per contributed question, with the count in parentheses. The lead baseline is selected after seeing results.

| Tournament | Rank | Total / prize line | Ours | metac-agent-claude-opus-5-5 | Best listed metac baseline |
|---|---:|---:|---:|---:|---|
| Fall FutureEval | 32/954 | 1,759.8 / 532.7 | 17.1 (103) | 18.3 (102) | autocast-experimental 23.0 (102) |
| Market Pulse Q4 | 7/324 | 895.7 / 365.0 | 26.3 (34) | absent from printed top 12 | claude-fable-5-2-high+asknews 11.6 (13) |
| MiniBench Nov 2 | 18/432 | 607.3 / 680.3 | 10.3 (59) | 11.3 (59) | autocast-experimental 16.3 (59) |
| MiniBench Nov 16 | 63/561 | 427.5 / 692.8 | 7.5 (57) | 13.4 (57) | claude-code-latest 14.4 (57) |

- **Fall.** The Opus gap shrank from 3.3 to 1.2 per question in a week. The board still puts us 108.4 total points behind that bot and 590 behind experimental Autocast. Preseen led at 29.3 on 97. Similar model labels do not establish identical tools, effort or question sets. Without their question scores I cannot pair the comparison, attribute the gap to a type or resolve a 1.2-point effect. The agent row also differs from the separate Opus + AskNews entry on MiniBench.
- **MiniBench.** Across the two finalized November waves, the same-model agent earned 1,432.5 to our 1,034.8 over 116 contributions each, a 3.43/q gap. About 84% of the total difference came in the second wave. One wave can swing 3–4/q on luck alone. The Nov 30 launch batch has zero spot rows at the journal cutoff. Its [series page](https://www.metaculus.com/tournament/minibench-2026-11-30/) lists Dec 18 as the end. Treat it as pending.
- **Market Pulse.** The observed difference from the leader, manticAI, is 163.0 points and **one** contribution (35 versus 34). The 51 maximum is a different denominator. Even the broad-coverage printed baselines contributed 35. The listing found 16 closed/resolved subquestions without a forecast, consistent with [the October windows identified earlier](https://github.com/edisonymy/forecast-scaffold/issues/42). Their availability to bots and eligibility need checking before multiplying 17 by any expected score. There is no corresponding series of 16 failed submissions in the ledger.

### A question audit exposes three different totals

I froze [bdf8148](https://github.com/edisonymy/forecast-scaffold/commit/bdf81484d21777e32f1bc5fb0581bf200a47e8c5), through 15:03 UTC Dec 13, with the latest resolution sync around 04:59 UTC. The 1,511 live forecast records cover 1,131 questions. The 2,068 lines of resolution history collapse to 1,128 IDs, of which 906 are resolved, 212 closed and 10 annulled. **897 have spot peer scores.** Nine resolved IDs lack one. A record is appended before submission. The overlay takes the latest journal ID and the API's latest forecast values. Neither proves which forecast the platform scored.

From Sep 28 first forecasts onward I count 597 questions, 375 with scores, averaging +13.54. All 375 latest IDs agree with the overlay. Here are the **local** type splits in points/q (n). A cell below 30 is a small sample. The journal lacks tournament IDs, so MiniBench batches and Pulse groups are inferred as described below. The residual is a Fall proxy. Do not substitute these sums for the board.

| Cohort | Binary | Multiple choice | Numeric | Discrete | Local total (n) |
|---|---:|---:|---:|---:|---:|
| Fall proxy | 16.0 (35) | 22.2 (31) | 10.5 (16) | 14.6 (23) | 1,753.3 (105) |
| Oct 5 | 8.9 (36) | 11.6 (3) | 16.6 (11) | 17.9 (9) | 699.7 (59) |
| Oct 19 | 6.6 (27) | 8.5 (1) | 4.3 (19) | 17.6 (12) | 478.3 (59) |
| Nov 2 | 5.4 (19) | 42.6 (6) | 21.6 (13) | 8.9 (22) | 835.5 (60) |
| Nov 16 | 11.7 (22) | −1.3 (6) | −3.4 (15) | 14.3 (15) | 413.5 (58) |
| Pulse | — | — | 26.7 (20) | 25.9 (14) | 895.7 (34) |

**The discrepancy survives using the actual tournament list.** In the same Nov 2 CI report, by-type sums total 835.5 over 60 while the leaderboard credits 607.3 over 59. Subtracting [Rosstat 46616](../bot/journal/traces/2026-11-02-0e5eb680.json) alone (+228.25) reproduces the published total to rounding. The remaining five MC questions average +5.5. Only the platform can confirm which entry was excluded.

Nov 16 also disagrees, 413.5/58 versus 427.5/57. Both listings show zero never forecast. The Dec 12 Fall by-type report covers only 95 versus 103 credited and flags five apparently missing despite 103/103. Its overlay and leaderboard can be at different stages. No evidence here that each such difference costs points.

**Resolution corrections persist indefinitely.** [Sync](../bench/sync_resolutions.py) skips final IDs and its unchanged check omits regular scores, coverage, PIT and record ID. Both Dec 12 jobs' non-null resolution fields disagree with the frozen spot rows on 44658 (sign), 44690 (0.97 to 5.98), 45365 (yes to no), 45752 (annulled), [46869](../bot/journal/traces/2026-11-17-8a2fb522.json) (6,039 to above 6,800) and [46877](../bot/journal/traces/2026-11-18-a803b563.json) (106,380 to 110,488). The last two are Nov 16 questions.

Rescoring the unchanged CDFs moves their *baseline* scores from +37.26 to −195.60 and +34.04 to +55.48. The peer reference and prize eligibility may also change. Never add those deltas to the leaderboard. A faster scheduler alone would leave all six frozen.

**Coverage needs a receipt.** [46123](../bot/journal/traces/2026-10-06-6c748cc5.json) was recorded 14 seconds after its actual close, has zero platform forecast values and no spot score. An early close is possible. [46709](../bot/journal/traces/2026-11-08-ecd9d053.json), the replacement high-yield series after 46214 was annulled, hit 16 CDF validation errors before [the Nov 7 fix](https://github.com/edisonymy/forecast-scaffold/commit/effd013). It then acquired a 252-value forecast, 17.5% time coverage and a regular peer score, but no spot score. This is a plausible part of the Pulse gap. The precise cutoff responsible is unknown. The [failure log](../bot/journal/failures.jsonl) ends Nov 17. The recorded failure on 46872 was followed by a scored submission, and [#38](https://github.com/edisonymy/forecast-scaffold/pull/38) covers the launcher failure. An empty log cannot certify coverage.

## What the recorded experiments support

All intervals below are exploratory 90% block bootstraps. See the reproduction notes for pairing, exclusions and limitations.

### Timing is the strongest result

The [seasonal and MiniBench rules](https://www.metaculus.com/notebooks/38928/bot-tournament-resources-page/) give a three-hour window. Of 549 short-window records with close times, 548 were journaled at least 155 minutes before close, median 175.5 minutes. This describes attempted forecasts conditional on appearing in the journal. There is little reason here to delay coverage for more research. The [queue](../bot/run_bot.py) already puts new questions ahead of refreshes.

For Pulse, **the sum of spot peer scores matches the board** (+895.65 versus +895.7), whereas the regular peer sum is +911.15. The latest saved distribution reproduces 32 of 34 spot baselines to 0.01 point. AMD revenue 46192 rebuilds to +76.10 versus +68.18, and NVIDIA GAAP margin 46249 to +67.03 versus +34.77. An earlier AMD forecast reproduces +68.18. Neither the latest timestamp nor access to the submitted CDF settles the scoring clock. I excluded both from timing deltas.

| Same question, same outcome, last saved forecast compared with… | n | Mean gain | 90% interval by post | By close day |
|---|---:|---:|---:|---:|
| First | 32 | +19.39 | +8.28 to +31.08 | +10.96 to +29.01 |
| Penultimate | 32 | +3.57 | +0.47 to +6.09 | +2.56 to +5.10 |
| First, dropping the two largest gains | 30 | +11.86 | +6.47 to +18.49 | — |

21/32 improved on the first forecast. [VIX 46245](../bot/journal/traces/2026-11-22-fe7994c3.json) moved from median 21.0 to 35.87 after the new Cboe close of 35.89, then resolved 35.08 (+128.2 versus first). It also crossed the version change. Market moves, repeated draws and model settings are intertwined. The [bot](../bot/run_bot.py) passes no community number in the brief, and only reads the platform center for binaries. These results cannot be credited to a community reveal. The 34 scored Pulse IDs cost 304 recorded forecasts, $504.67 in journal cost units including $460.15 after first coverage, or $13.53 extra per ID. We can value the terminal update without assuming every intermediate call was necessary.

### What v0.6 actually changed

[PR 37](https://github.com/edisonymy/forecast-scaffold/pull/37) changed effort, research tools, search target and aggregation together. Opus 5.5 spans the comparison. Rank and question mix changed simultaneously.

| Version on latest record | Scored / IDs | Spot/q | Outside Pulse | Subscription records incl. refresh | Mean / median cost per record |
|---|---:|---:|---:|---:|---:|
| 0.5 | 354 / 430 | +13.02 | +11.85 (328) | 641 | $1.60 / $1.50 |
| 0.6 | 21 / 167 | +22.17 | +22.47 (13) | 198 | $1.91 / $1.78 |

**Too early for an accuracy verdict.** Eight of the 21 are Pulse refreshes. The other 13 are eight MC, three binary, two discrete and zero numeric. Faster-resolving questions enter first. Neither finalized November wave tested v0.6. Average recorded subscription cost is up about 20%, inside the owner's rough 2× criterion. Subscription amounts are list-price estimates and exclude work that failed before journaling. PR 37 fixed double-counted per-run costs, so compare record totals.

- In 1,934 versus 594 successful subscription research runs, medians rose from 73.6 to 93.7 seconds, 4 to 5 recorded searches, 5 to 7 listed sources, 10 to 15 turns and 4,195 to 5,713 output tokens. The configured 10 searches are guidance. [Depth](../bench/depth.py) shows a rolling median of zero raw reads, compatible with **1,645 successful and 135 failed** raw calls across v0.6 subscription runs. 261/594 runs and 101/198 records had a success, including 77/111 numeric or discrete records. A zero baseline also bypasses its ratio alarm.
- [Raw fetch](../bot/research_tools.py) keeps tables and text but excludes PDFs. A successful HTTP response may lack the requested value. The temporary log contains a host and character count. [Trace collection](../bot/run_bot.py) retains counts, discards the log, and combines last-attempt CLI usage with raw counts over both attempts. Two v0.6 subscription runs show a first-attempt error. Neither successful fetch counts nor distinct source strings establish independent verification.
- Across short-window questions with unequal counts and no recorded repair, the member with most versus fewest searches scored **+1.30** (270, −1.49 to +3.52). Most versus fewest listed sources gave **−0.10** (265, −2.87 to +1.61). These comparisons hold question difficulty fixed but search effort responds to difficulty within a run. They do not estimate the return to assigning extra searches.
- Last-provider means were subscription +13.59 (364) and OpenRouter +11.60 (11). A pooled provider comparison would be misleading. Across 52 fallback records including refreshes, 50 had zero recorded searches in every successful run. [46065, −90.3](../bot/journal/traces/2026-10-09-eaf72626.json) had three such runs with 5/5/3 sources. Two cited the local journal after live tools failed. The first 51 records predate [the Oct 16 parity and isolation fix](https://github.com/edisonymy/forecast-scaffold/commit/acfff1d). The only later example, [46215](../bot/journal/traces/2026-11-22-3c3ea640.json), logged 7/6/6 searches and ten successful raw reads. Keep failover. Its current parity is unproven.

### Calibration and the cost of aggregation

The overlay's PIT (probability integral transform) takes one grid edge and omits out-of-range strings. Among 189 numeric/discrete spot rows, 37 of 174 non-null PITs fall outside 0.10–0.90. The 15 omitted outcomes include both Spain and several strong wins. A 50% escape bucket should not count as a guaranteed 10% tail surprise.

For each observed bucket I integrated a uniform draw between its two cumulative probabilities. This is the expected randomized PIT tail indicator, which handles both discrete outcomes and escape bins. The full descriptive estimate is 24.0%. Excluding Pulse and the two disputed resolutions gives **23.3% outside the middle 80%** (153, 18.9–30.3%) and **54.0% outside the middle 50%** (47.7–63.2%). The outer estimates are similar for numeric (23.8%, 72) and discrete (22.9%, 81). Mild underdispersion is plausible. A universal multiplier is a poor bet.

The 139 binaries have Brier 0.1405. By submitted probability band, observed YES counts were 1/22 below .10 (mean .054), 3/31 at .10–.25 (.153), 32/64 at .25–.75 (.455), 14/15 at .75–.90 (.810) and 7/7 at .90+ (.927). All but the two middle-sized samples are small. The high shoulder goes the opposite way from the old [#10 pilot](https://github.com/edisonymy/forecast-scaffold/issues/10). Neither automatic flattening nor extremizing has earned a place.

I replayed the recorded independent runs using the current pooling logic. This isolates the **combination step** on predominantly old, lower-effort inputs. It cannot estimate the full v0.6 effect.

| Alternative minus comparator, points/q | n | Mean | 90% interval |
|---|---:|---:|---:|
| Quantile pool minus average member score | 152 | +1.74 | +0.74 to +2.60 |
| Quantile pool minus submitted supervisor | 149 | +0.89 | −1.04 to +2.97 |
| Mean of member CDFs minus quantile pool | 152 | +0.19 | −0.75 to +1.78 |
| Same, omitting the two unit errors below | 150 | −0.16 | −0.78 to +0.59 |
| Widen pooled offsets from median 1.3×, keep incumbent on 18 infeasible rows | 152 | −1.53 | −2.64 to +0.39 |
| Binary geometric odds minus average member score | 139 | +0.58 | +0.39 to +0.79 |
| Binary geometric odds minus submitted supervisor | 136 | +0.70 | +0.17 to +1.32 |
| Binary arithmetic mean minus geometric odds | 139 | −0.22 | −0.36 to −0.09 |

A mean of member scores represents choosing one member uniformly. Pooling can win mechanically under log loss through variance reduction. The comparison cannot establish that a third run beats two. Restoring the two revised outcomes gives +1.72 for the quantile pool over a random member and +0.19 for CDF averaging over quantile pooling (154). CDF averaging gained 2.07/q on 38 Fall-proxy cases but lost on three of four MiniBench batches. Its largest win (+54.3) was an accidental benefit from a unit error.

## What the traces say

I read all three research runs on the five lowest spot scores among 60 questions with a recorded resolution from Nov 29 through the cutoff (+22.52/q across those 60), plus earlier losses and informative wins. The following are statements about evidence available **in the traces**. The outcome alone cannot verify the causal story.

| Question | What was known and what failed |
|---|---|
| [Paraguay River 46575](../bot/journal/traces/2026-11-06-205401f3.json), −57.4 | All three saw the falling gauge. One cited a 7–15 day resurgence warning, another a 2023 rise to 3.59 m. Two judged 75–80% below 2.2 m, yet all three declared 50%. The recorded 2.48 m median is **conditional on staying inside**. The realized 3.96 m was high. Allowing their true downside belief would have hurt this time. |
| [Salesforce 46883](../bot/journal/traces/2026-11-20-44ddb71b.json), −44.3 | All three separated GAAP earnings from investment marks and located the IPO after quarter-end. Only one quantified the secondary-trade route to an earlier mark. 10/12/10 searches, zero raw fetches. EPS 2.47 sat in the 88.67–88.77% bucket despite exceeding the conditional p90 of 2.37. The score cannot tell us which holding explained the beat. |
| [Lake Mead 46573](../bot/journal/traces/2026-11-05-26d70b8f.json), −30.9 | All three knew the October study missed the level by about 3.5 ft after storms. They reused its projected change or a similar projection. None shows a distribution of remaining-month changes after comparable surprises. 1,041.35 exceeded all three p90s. |
| [Adobe 46569](../bot/journal/traces/2026-11-09-53fde3bc.json), −28.1 | Runs normalized the denominator and found four consecutive upside errors. One p90 was 9.8%, above 9.474% realized. The others were 8.9 and 9.1. Averaging full CDFs would have gained 31.1 versus the quantile pool here. |
| [VigiEau 46723](../bot/journal/traces/2026-11-12-37e505e7.json), −18.6 | They knew of the Oct 31 expiry cliff and upcoming Nov 15/30 expiries. No count of exposed departments appears. One run flagged 23 missing departments on another site. Fourteen realized, in a bucket spanning 9.43–10.79%. A binary tail label hides this ambiguity. |

### Two large losses, different mechanisms

[Spain 46843](../bot/journal/traces/2026-11-16-6e7cecd9.json) and [Korean eggs 46865](../bot/journal/traces/2026-11-17-f638cbee.json) indeed sum to −232.7 spot peer points in the frozen overlay. Zeroing both as a thought experiment still leaves the Nov 16 board 32.6 points below its line if both counted unchanged. Their joint size is real. The proposed diagnosis needs separating.

- **Spain.** The contract measured combined average audience. Every run cited Infobae, considered carriage and noticed the problem comparing July 2023 with a multi-channel November event. Run 3 priced exceeding 10 million at 1%. The other two omitted it. The supervisor kept the lower escape and omitted the upper, leaving the 0.1% platform floor. The current [pool](../src/forecast_scaffold/core.py) averages only declared escape masses. On these very inputs it keeps 1% and gains **50 ln(10) = 115.1** points. This mechanism has already changed. A CDF mean would dilute that lone declaration and surrender 45.8 of the gain.
- **Eggs.** All found the correct 7,243 series, a recent 7,354 step and plausible downward pressure. The record's dispersion estimate uses about two steps and SD 270 won. Realized 6,870 was only ten won below p10 of 6,880. With no declared escapes, standardization and the long interpolation to the 5,500 boundary put only 0.221% in the resolving bucket. Baseline was −35.6, peer −85.7. The field was unusually good here. The current pool improves only 0.3. Run 2's p10 of 6,850 gave much more local density. Check historical changes over the actual update horizon before diagnosing general overconfidence.

### An error that a good score concealed

In [October payrolls 46189](../bot/journal/traces/2026-10-12-4c6d72c9.json), medians were 62,000, 55 and 60. In [November payrolls 46752](../bot/journal/traces/2026-11-14-894dc1e4.json), they were 88,000, 82,000 and 83. The prose and the former supervisor explicitly identify thousands versus jobs. Both submitted forecasts beat peers. The uncorrected pooled medians would be 20,705 and 56,694. A small number passes bounds checks, and dispersion in the same mistaken unit can be internally consistent.

Scanning 290 latest pooled numeric/discrete records for a ratio above ten between widest and narrowest runs found exactly these two, both before v0.6 (0/80 after). This retrospective screen can miss unanimous errors and flag genuine disagreement. It is useful for auditing, never for multiplying a run by 1,000 automatically. In November the outcome was −6,000, so even the broken pool happened to beat the submitted baseline by 12.9. **Process quality and realized score can point in opposite directions.**

The reverse also occurs. [Percy 46138](../bot/journal/traces/2026-10-11-ac1e65aa.json), −104.0, priced a 61-day silent tracker and a similarly long prior autumn gap. All runs put 5–6% on Massachusetts. I found no clear misreading of the latest-ping contract. [Broadcom 47009](../bot/journal/traces/2026-11-25-c782a9de.json), +47.3, is a useful positive control for Salesforce. The runs built an explicit bridge from non-GAAP guidance through adjustments, taxes and share count to GAAP EPS. They succeeded with zero raw calls. A tool quota would miss the distinction.

## What has changed outside this repo

1. **The frontier is competitive, with large uncertainty.** [Spring results](https://www.metaculus.com/notebooks/45373/spring-2026-futureeval-analysis/) and the [Dec 1 Summer analysis](https://www.metaculus.com/notebooks/46787/futureeval-summer-2026-results/) put the top bot team's gap to Pros at −1.25 then −0.26. The latter used 97 shared questions, 95% interval −6.47 to +5.96. Four individual Pros still beat every bot. [Fall](https://www.metaculus.com/notebooks/45615/announcement-of-futureeval-fall-2026/) is ongoing. A [Cup win](https://www.metaculus.com/notebooks/45734/announcing-the-metaculus-cup-summer-2026-winners/) is a different tournament and information regime.
2. **Research quality has a better case than raw volume.** The [Spring survey](https://www.metaculus.com/notebooks/45382/bot-survey-spring-2026/) found no significant feature. The [Summer survey](https://www.metaculus.com/notebooks/46788/summer-2026-futureeval-bot-maker-survey-results/) covered 55 primary entrants, fewer per test. Scraping correlated +.43 with average score, cost +.51 and missed questions −.40. All three precommitted tests, including more sources (+.16), missed significance. Team resources and model choice confound these associations. The strong source-count rationale in [config](../config/forecast.toml) needs qualification.
3. **Top systems disagree about architecture.** [Metaculus's account of Laertes](https://metaculus.substack.com/p/for-the-second-season-running-we) describes a fresh web-enabled critic for up to five rounds and multiple models at roughly $3–5/q. That is a winner's description with no matched ablation. [Nostreambot's open code and current description](https://github.com/No-Stream/nostreambot-metaculus-bot) combine resolver-page reads, history for recognized series, gap-filling research, residual audits and pointwise CDF averaging. Its current tree can differ from the Summer entry. Borrow the resolver and history checks. We tested the CDF idea above. [Public Autocast](https://www.metaculus.com/notebooks/46909/introducing-autocast/) uses several frontier models. The experimental leaderboard configuration is unknown.
4. **Keep the comparisons straight.** The [forecasting-tools alias](https://github.com/Metaculus/forecasting-tools/blob/main/forecasting_tools/forecast_bots/template_bot.py) now points to the Fall template. The [starter's main](https://github.com/Metaculus/metac-bot-template/blob/main/main.py#L652-L659) configures one research report and five predictions, with a separate parsing path for numerical answers. Neither establishes how [metac-agent-claude-opus-5-5](https://www.metaculus.com/accounts/profile/309063/) ran. [Fable 5.2](https://www.anthropic.com/claude-fable-and-mythos-5-2) merits a future matched canary if available on the existing subscription. On Nov 16 its agent row was +13.2 versus Opus +13.4 over 57 each. A release announcement is weak evidence of a forecasting gain.
5. **New research suggests better controls.** [ForecastGym](https://arxiv.org/abs/2611.23045) froze 614 evidence states on 150 market questions. Post-resolution searches leaked answers on up to 92% despite date filters, and search backend choice moved Brier by up to .043. [Forecast-Dojo](https://arxiv.org/abs/2609.28876) reports research gains across 12 models but no consistent accuracy gain from persistent notes. Keep timestamped inputs for diagnosis and test new retrieval prospectively. These market studies cannot price a gain on Metaculus.
6. **Test the scoring rule and the information boundary together.** [LEAP](https://arxiv.org/abs/2609.01337) isolates evidence contributions and reports calibration improvements on fixed evidence. Multiple articles can still share an origin. [Scoring-rule experiments](https://arxiv.org/abs/2608.28482) find different calibration behavior after training against Brier versus log reward. [Two Heads](https://arxiv.org/abs/2609.33257) finds gains from learned linear pools of heterogeneous models on ForecastBench. None directly tests three draws of this model under spot log scoring. Transfer the paired designs and auditability. Keep the single-model constraint.

## Ranked decisions

The ranking weighs expected value against cost, failure risk and portability. Prices are marginal estimates relative to $1.91 per v0.6 subscription forecast ($1.77 on numeric/discrete). For planning, 10% more work in one of three numeric slots would add about $0.06/q. None changes priority for first coverage.

### 1. Reconcile verdicts, scores and receipts — implement the read-only part now

**Mechanism and return.** Show IDs with changed resolutions, missing spot scores and apparent coverage holes. Compare the overlay count and sum to the board every time standings run. This branch does that using the already fetched data. The immediate payoff is finding a misleading readout before acting on it. Direct score gain is zero.

**Next test.** On the next ordinary report include the two finished November waves. Expect 46869/46877 where the API exposes those resolution strings, 46709 without spot and the two count/sum warnings. Inspect the apparent five Fall gaps by ID. A difference can mean lag, eligibility or representation. If it persists after settlement, re-fetch the affected IDs in the offline sync, append versioned corrections and keep the original as-of view. Capture accepted submission time, tournament ID, spot timestamp when supplied and forecast identifier or digest separately after successful POST. Match against the spot baseline before attributing scores to a refresh. Keep the original journal immutable. Check that the two revisions propagate through all consumers, including [phase comparisons](../bench/analysis/phase_pools.py) which currently skip annulments instead of invalidating an earlier resolved row.

**Cost and stop.** $0/q, zero extra requests in this patch. A targeted recheck would cost one platform read per flagged post plus rate-limit time. No new live dependency. If IDs cannot be verified, retain the warning and do not rewrite outcomes or infer missed points. Test reopened, annulled, zero-score, absent-field and unchanged rows before enabling any automated correction.

### 2. Make units and the scored distribution visible before changing numbers

**Mechanism and return.** Attach the resolution unit and scale to each run's point estimate and dispersion in shadow output. For example, distinguish jobs rounded to thousands from a forecast expressed in thousands. Retain per-run dispersion basis, the two escape masses, and submitted bucket quantiles in the analysis view. Today [validation](../bot/run_bot.py) catches malformed bounds and some internal width contradictions, while [pooling](../src/forecast_scaffold/core.py) assumes a common unit. Each run can be internally consistent and the pool meaningless. Expected gain is fewer invalid comparisons and rare scale mistakes. The two payroll scores cannot estimate it.

**Cost, risk and test.** $0 model cost for the included history screen and a derived display. One short unit field per existing run should cost under $0.03/q if total work rises at most 1.5%. No extra model calls. Try fixtures for jobs/thousands, fractions/percent, percentage points/basis points, log scales and legitimate multimodality. Audit prospective flags and a random unflagged sample blind to outcomes. Reject any automatic conversion or retry on mere disagreement. If the field parrots the header while examples remain inconsistent, drop it. Verify trace sizes, no extra failures and unchanged first coverage.

A related decision should wait. The scaffold's own 50% per-side escape limit binds on four scored latest CDFs. Three escaped on that side, including [Meta EPS](../bot/journal/traces/2026-10-19-cb55d2a8.json), where the text said about 96%, and [Swiss drought](../bot/journal/traces/2026-11-04-11b8ceee.json). Paraguay went the other way. Log an unconstrained shadow belief and test API feasibility offline before even considering relaxing it. Four observations do not identify a better limit.

### 3. Test one independent run with verified series history

**Mechanism and return.** For targetable series, give one existing run direct access to a dated source table and a small deterministic summary of same-horizon changes. Include the as-of release, units, vintage, observation count, missing periods and update cadence. Show raw observations or provenance so it can reject a bad match. For step series report both calendar windows and actual updates. For an administrative count identify scheduled expiries where published. No target width or direction. The [current checklist](../skills/forecast/references/research.md) already requests comparable changes. The missing piece in the egg, Mead and VigiEau traces is a reproducible sample. The expected effect is better local mass and fewer common stale anchors. Magnitude is unknown.

**Cost and risk.** Start with a model-independent table reader operating on text/CSV already fetched in that run. One slot, no extra agent, about $0–0.06 per eligible question if the work fits the assumption above. Measure actual cost and latency against simultaneous plain runs. Different definitions, future revisions, sparse series, duplicated feeds and calendar effects can make this actively harmful. An unsupported source simply gets ordinary research. Keep the other runs independent. No shared dossier, blocking validation or new pass.

**Confirm or kill.** Before collecting outcomes, define eligibility from the question alone and randomize the experimental slot among the three. First use a small blind dry-run smoke test on open questions for provenance, cost and latency.

If sound and approved for live use, compare that member against the mean scores of its two contemporaneous controls. Freeze inputs at forecast time. Log assignment, source match and failure even on a miss. Primary endpoint is paired log points on every eligible assignment, including failed retrievals with usual research. Secondary endpoints are adjudicated unit/vintage correctness, randomized PIT, raw-read success, time to first submission and cost.

Use a separate prospective window, aiming for at least 100 eligible resolutions across multiple series and release weeks, then confirm on a later window. Cluster by series/event and week.

A positive lower 90% bound with sensible traces, preserved coverage and cost below roughly 2× warrants wider use. Harm, systematic mismatch or no evidence-quality improvement kills it. An inconclusive interval leaves the default alone. Measure the full pool against a randomized all-plain control before claiming a deployment gain.

### 4. Keep Pulse refreshes and measure marginal value by horizon

Add a read-only first/penultimate/last report keyed by scored submission and time remaining. The observed +19.39/q is strong enough to protect existing updates. The next opportunity is learning where late information changes the forecast. **Incremental cost $0/q** using existing forecasts. Repeated tickers and the common November shock can inflate the estimate. Compare every standing path by time-to-close on the next quarter, separating earnings and recurring spreads. If the last gain vanishes with corrected spot attribution or on new windows, withdraw the timing claim. Do not change scheduling or displace any new question.

## Decisions deferred or rejected

- **No new floor, forced widening, recentering or logit temperature.** Coverage is uncertain, widening loses on the point estimate, and the binary shoulder reversed. No MiniBench-specific prior table.
- **No wholesale CDF switch, fourth run or reinstated supervisor.** Little paired support for the first, no marginal third-to-fourth test, and no supervised gain. A Laertes-style debate is a different, untested, potentially expensive architecture. The [portable skill](../skills/forecast/SKILL.md) still suggests a reconciler and crowd blending. The headless system embeds it but requests one answer and pools outside. Separate the two instructions when next editing the prompt. No evidence of a hidden billed supervisor in v0.6.
- **No universal search quota, purchased news feed, forced source diversity or model switch.** Search depth is up. Within-question returns are unresolved. Verify source fit before buying more volume. [#8](https://github.com/edisonymy/forecast-scaffold/issues/8) and [#9](https://github.com/edisonymy/forecast-scaffold/issues/9) are preregistrations on other designs. Neither is a completed live result.
- **No copying a crowd number, retrying resolved questions on today's web or fitting to the prize line.** A leaderboard gap is a reason to investigate. Independent live judgments and held-out outcomes are the tests.

## Reproduction and limits

Run `python bench/analysis/astra_dec_2026.py` with the snapshot in Git history and its traces present. Optionally pass `--list-log PATH` to the UTF-8 job log from 48956492569 for the six-ID cross-check. The two alternate numeric resolutions are explicit in the script. No token is needed for the replay. For the rolling check use `python bench/depth.py --as-of 2026-12-13T15:04:00+00:00`. The live board and peer changes cannot be reconstructed from our own forecasts alone.

- Deduplicate by question, latest forecast time and last overlay line. Use platform question type since the journal folds discrete into numeric. For description, retain the frozen historical scores. For short-window comparisons exclude Pulse, the two disputed outcomes and 46616. One of 153 continuous rows lacks a multi-run pool. The alternative version adds both corrected outcomes. Launch batches are IDs 46073–46133 except 46132, 46352–46411, 46601–46660, 46821–46880 and the 60 observed in 47090–47160. Pulse is repeated IDs plus 46198, 46214 and 46709. These are snapshot-specific audit groupings and have no role in forecasting.
- [Platform formulas](https://github.com/Metaculus/metaculus/blob/main/scoring/score_math.py) give same-question peer deltas of 100 times the natural log probability ratio for categoricals and 50 times the log bucket-mass ratio for numeric/discrete, holding other forecasts fixed. Use the [right-closed bucket scorer](../bench/analysis/minibench_numeric_tails.py), logged scaling and smooth CDF builder with each arm's own escapes. Baseline levels are distinct from peer scores. Member comparisons use research estimates before final platform normalization, with the 0.001 MC floor as a proxy. Search comparisons average ties, omit equal counts and skip recorded repairs.
- Resample clusters with replacement 10,000 times, seed 20261213, preserving question weights and pairing. Main clusters are first-forecast ISO weeks (7–10 blocks depending on endpoint). Pulse uses 11 posts and a nine-close-day sensitivity. The central 90% ranges can be optimistic with so few blocks and correlated events across weeks. Tests are exploratory, unadjusted for multiplicity. Revisions outside the two observed, withheld rows, spot eligibility, unresolved long horizons and selection of winners all limit inference.
- [Review-loop](review-loop.md) footprint is unchanged. Three planned medium calls, 2,907 lines in `bot/run_bot.py`, 15,534 characters in the medium binary base system or 17,951 with source minimum, checklist and P section (non-blind, ordinary horizon, fixed Linux temporary path). The numeric equivalent is 18,573. No extra production tokens or calls.
