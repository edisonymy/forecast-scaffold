# Research access and journal review, 27 December 2026

## What changed

I reviewed the active repository from `e239d7a` through `80fad74`. The 16 changes
outside the automated journal updates include 15 with an Opus 5.6 co-author trailer
and one credited to Claude. Those trailers identify contributions. They cannot establish
why someone made a change.

No tracked file disappeared in this range. The journal gained 21,845 lines across 66
files, with no deleted lines. The previous forecasts, resolutions and provider spending
records are byte-for-byte prefixes of the new files. I matched all 43 Opus 5.6 primary
forecasts to traces with an acknowledged submission. The five additional rows were
short-horizon subquestions linked to those forecasts.

The history does show decisions that changed research or coverage.

- `6820fc0` removed the AskNews integration and its tests on 19 November. The change
  was recorded in the changelog and predates Opus 5.6. The review did not establish
  an accuracy benefit that would justify restoring the paid feed.
- `6c2384b` relaxed limits on forecast values and kept usable answers after a retry
  for too few sources. `399f883` moved Animal Futures refreshes to weekly and stopped
  refreshing three long questions. Their standing forecasts remained in place.
- `cd9005f` moved the session into the sandbox on 24 December. I counted 22 visible
  approval or read-permission errors in stored calculation excerpts before the change.
  The 27 later runs recorded zero CLI permission denials, 148 successful Bash commands
  and eight failures. A command failure alone does not establish a permission denial.

## Evidence from the research runs

| Provider | Runs | Successful raw reads | Failed reads | Empty reads within successes |
|---|---:|---:|---:|---:|
| Subscription | 117 | 1,113 | 262 | 15 |
| OpenRouter | 12 | 57 | 7 | 1 |
| Total | 129 | 1,170 | 269 | 16 |

These are sums of the `usage` counters in the 43 traces, including both spellings of
the Opus 5.6 model name. All 129 runs returned a usable estimate and reported a web
search. A failed request need not mean a missing source. The raw failure counts include
48 HTTP 404 responses. Conversely, an HTTP success can hide a blank page. The surviving
traces cannot tell us about entire jobs that never wrote a record.

## Reproduction and follow-up

I checked the existing Sharp Search connector using its authenticated diagnostic, then
tested the installed reader in a disposable Linux container behind an authenticated test
proxy. On the public r/space index and Amazon book page ASIN 054792822X, ordinary reads
returned HTTP 200 with only a title or a shopping prompt. With the new routing, the same
`fetch_raw` calls returned the subreddit feed and the book listing. These are two
examples on one network. Site responses may differ on the tournament runner.

The [expanded access panel](../bench/access/README.md) subsequently confirmed the Reddit
result. On that run the proxy refused a non-public address for Amazon. Both book
URLs are recorded as failures. Site coverage depends on the network and time.

The reader reuses the Sharp Search fetch module and the browser launcher from the
concurrent Claude worktree. There is no second search engine to choose or a hosted
connector credential to provision. To verify the boxed route after installation, run
`python bot/code_tools.py --selftest --require-readers` on the Linux runner.
Use `python bench/depth.py` to see how often Sharp or PDF extraction helped.
Measure any forecast score change on subsequent resolutions.
