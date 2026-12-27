# bot/ — the Metaculus FutureEval tournament harness

This directory proves the plugin's claim that one set of skills drives every surface: the bot is a
thin consumer that runs the **same `forecast` skill** headlessly against tournament questions.
No forecasting logic lives here — only API plumbing (`metaculus.py`), orchestration
(`run_bot.py`), and the public journal (`journal/forecasts.jsonl`, committed on every run as a
tamper-evident track record).

## Setup

1. **Metaculus**: create a bot account and get a token at metaculus.com/futureeval (participate
   page). Set `METACULUS_TOKEN`.
2. **Agent**: the default is the production command, `run_bot.agent_command()` (`claude -p`
   with a pinned model and effort level, the JSON envelope for cost/model capture, and
   `--allowed-tools` hardening); any headless agent CLI works via `--agent-cmd`.
   Auth options, pick one: a local subscription login (nothing to configure), a
   `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token` (subscription Agent SDK credit — the
   right choice for CI), or an `ANTHROPIC_API_KEY` (pay-per-token). Metaculus also sponsors
   LLM/search credits for tournament participants each season — check the current season's
   announcement and its request form.
3. **Provider** (`--provider`, default `subscription`): `openrouter` routes the same
   `claude` CLI through OpenRouter's Anthropic-compatible endpoint, billed to OpenRouter
   credits (e.g. Metaculus's sponsored $100) instead of the subscription. Needs
   `OPENROUTER_API_KEY`; a bare `--model claude-opus-5-6` is rewritten to the
   `anthropic/claude-opus-5.6` slug automatically. In `bot.yml` the OpenRouter step also
   runs as an automatic **fallback** when the subscription step fails (rate limit, auth
   outage): the rerun skips already-forecasted questions, so nothing double-submits.
   Caveats: `cost_usd` in the journal is the CLI's own estimate, which may not exactly
   match OpenRouter's billing (check openrouter.ai/activity), and Claude Code's built-in
   WebSearch tool is Anthropic-served — verify it works on this path before relying on it
   (WebFetch is client-side and unaffected).
4. Install the package once: `pip install -e .` from the repo root (the bot imports
   `forecast_scaffold.core` for the journal, validators, and CDF construction).

## The ladder (do not skip steps)

1. **Offline dry-run** — fetch real questions, run the skill, validate, record — no submission:
   `python bot/run_bot.py --tournament <id> --dry-run --limit 3`
   Watch the format-violation/skip rate; it should be ~0 before going further.
2. **bot-testing-area** — Metaculus's sandbox tournament; live submissions, no stakes.
3. **MiniBench** — the biweekly ~60-question fast tournament; the main leak-free iteration loop.
4. **The seasonal FutureEval tournament** — register the bot for the season; note the mandatory
   bot-maker survey to be prize-eligible.

## How a question flows

fetch open questions (skip ones already forecast, unsupported, closed, unbounded, or backed
off after repeated failures — see `journal/failures.jsonl`) → launch the tier's
**independent research runs** in parallel, each running the `forecast` skill on the question
brief (resolution criteria verbatim, options/bounds — never the fetchable "crowd": a bot
token only ever sees other bots' aggregates, which are journaled as a benchmark and withheld
from the agent) under a fenced-JSON output contract → validate each payload (`core`
validators; one repair retry with the errors quoted) → **pool** the runs → record to
`journal/` (the record carries exactly the numbers submitted) → submit (binary probability /
renormalized MC / percentiles built into a platform-valid CDF by `percentiles_to_cdf`) →
optional private comment with the reasoning (`--comment`).

That is the whole pipeline: three agent calls per question at the production tier, and no
stage that reads another run's work.

## The agent, in one place

`run_bot.agent_command()` builds the command every workflow runs, from two constants:
`AGENT_MODEL` and `AGENT_EFFORT`. The effort level is always passed explicitly. A model's
default is not ours to inherit: on 2026-09-22 a model switch moved the default down a level
and every research run shrank to about a third of the work, unnoticed for two months.
`bench/depth.py` now measures work per research run and flags a move in either direction.

`--model` and `--model-effort` override the two constants for a dry run. A tier's
`run_models` is the candidate slot: each entry (`model` or `model@effort`) takes one run,
counted from the last, so a new model forecasts the same live questions as the incumbent and
carries one run in three before it carries all of them. `bench/canary.py` scores it.

## Research tools

Use **WebSearch** to find sources and **`fetch_raw`** to open a URL. This one MCP tool
returns JSON and CSV verbatim and HTML as visible text with tables kept. Use `links=true`
on a report index to see download URLs, `find` for context around a figure, and the
returned `offset` to continue a long response or reach later matches. Menus and the
footer come after the page's own text. WebFetch is available for summaries.

For machine-readable sources, use `fetch_raw(url="feeds", find="inflation")` to search
the local directory. Open a listed example such as `fetch_raw(url="feed:sofr")`
or pass its URL with the desired series, geography and dates. The first line gives
the actual address to cite. Verify the series, observation period and units. A feed
can include forecasts, revisions, old observations or only an example record.
On some failed pages the tool suggests a related example without opening it. Adapt
the example to the question and check the returned record before using it.
See the [access panel](../bench/access/README.md) for recent measurements.

The tournament and practice workflows install three optional readers inside the research
environment. `fetch_raw` chooses a reader automatically.

- A complete PDF of up to 3 MiB goes to `pdftotext -layout`. For larger reports download
  the file in the shell. Scans without a text layer may need a different source.
- For an empty HTML body, a recognized verification screen, or HTTP 403, 406 or 503, the
  server tries the [Sharp Search page reader](https://github.com/Belluxx/sharp-search/blob/0bd65502f6e06bb12c970aaa6b9a1a4e610f26a0/src/fetch.py)
  once. An empty HTML response with status 202 is also eligible. The response labels
  the Sharp reading and the original HTTP status.
  Login requests, rate limits and denied addresses do not trigger this fallback.
- Chromium can fill in short script-built pages. If the page has text but the table
  is missing, use `render=true`. For navigation, pass up to three exact public
  control labels as `clicks`. Use `download` for one final data button. Each call
  opens a fresh context. Keep the whole sequence in one call. The browser only
  permits GET, HEAD and OPTIONS requests through the box proxy. Forms requiring
  POST, sign-ins, CAPTCHAs and multi-window flows may be unavailable.

The GitHub Actions runner gives each research run a temporary working directory.
The reader can save a requested CSV, TSV, JSON, JSONL, XML, TXT, XLSX, ZIP or PDF
there under a generated name, up to 64 MiB per file. Use `save=true` alone for
a direct URL or feed. It streams the complete response through the sandbox proxy
and returns a path for Python. Use `download` for a button on an interactive page.
The ordinary text reader still caps downloads at 3 MiB. Check the date, format and
units of the data. Treat archives as untrusted, inspect member sizes and names
before reading individual entries, and never execute downloaded files.
The run directory is removed during cleanup. Other runs cannot rely on its files.

```python
# MCP tool call
fetch_raw(url="feed:claims-us", save=True)
fetch_raw(url="https://www.ons.gov.uk/economy/inflationandpriceindices/timeseries/d7g7/mm23",
          download="Download CPI ANNUAL RATE 00: ALL ITEMS 2015=100 as csv")
```

In the shell, pass the saved path as the first argument to a script such as this.
This example averages the last twelve reported annual rates in the ONS file.

```python
import csv, re, statistics, sys

with open(sys.argv[1], encoding="utf-8-sig", newline="") as stream:
    rows = list(csv.reader(stream))
assert any("D7G7" in row for row in rows)
monthly = [(r[0], float(r[1])) for r in rows if len(r) > 1
           and re.fullmatch(r"[0-9]{4} [A-Z]{3}", r[0]) and r[1].strip()]
assert len(monthly) >= 12
print(monthly[-1], statistics.mean(v for _, v in monthly[-12:]))
```

To repeat a public export over multiple series, one shell command can run a
Python script using the skill's browser launcher. This example uses one browser
and verifies that the two downloaded files identify the requested series.
Keep processing inside the run. Use the ordinary reader or publisher feeds if
the browser is unavailable. The shell still uses the sandbox network proxy.

```python
import csv, re
from pathlib import Path
from playwright.sync_api import sync_playwright
from skills.forecast.scripts.browse import launch

with sync_playwright() as pw:
    browser = launch(pw)
    try:
        page = browser.new_page(service_workers="block", accept_downloads=True)
        page.route("**/*", lambda r: r.continue_() if r.request.method == "GET" else r.abort())
        for series in ("d7g7", "d7bt"):
            page.goto("https://www.ons.gov.uk/economy/inflationandpriceindices/timeseries/"
                      + series + "/mm23", wait_until="domcontentloaded", timeout=20000)
            with page.expect_download(timeout=12000) as export:
                page.get_by_role("link", name=re.compile("Download .* as csv$", re.I)).first.click()
            path = Path(series + ".csv")
            export.value.save_as(path)
            with path.open(encoding="utf-8-sig", newline="") as stream:
                assert any(series.upper() in row for row in csv.reader(stream))
    finally:
        browser.close()
```

If a control is missing, later clicks stop and the response says which action
failed. Look for an ordinary link or a publisher feed. Optional reader failures
leave ordinary text available. A failed source is never counted as a different
source's success. If code tools are unavailable, open a direct CSV URL with
`fetch_raw` and use `find` or `offset` to read the data.

`scripts/install_sharp.sh` verifies the vendored upstream module and Python wheels by hash and
installs them in the research venv. The worker runs in a fresh process for each page.
The [MIT-licensed source](vendor/sharp-search/LICENSE) is stored as data until installation.
An outage at the upstream file host cannot disable the reader on a new runner.
It uses the box proxy for DNS and IP checks and checks the run's domain rules before
every request. It has no hosted MCP key, model login, personal browser profile or
JavaScript helper for Sharp. The pinned Sharp module starts a Safari-style session
and can retry a sparse or refused response using link-preview user agents. To measure
coverage without the preview requests, use the benchmark's `--no-preview-agents`.
The shared production setting was not changed by the measurement. Outside the box
the original standard-library reader works on its own.

The server refuses anything that is not a public http(s) address, re-checks every redirect,
and takes its domain deny-list as a launch argument: the sites a blind run may not WebFetch
it may not fetch raw either. Each call counts once in `usage.fetch_raw` or
`usage.fetch_raw_failed`. Directory lookups count separately as `feed_lookups`.
The counters `fetch_raw_sharp`, `fetch_raw_browser`, `fetch_raw_pdf` and their
`_failed` variants record the last optional reader attempted per call.
`python bench/depth.py` totals them.

### The shell (`--code-tools`)

With `--code-tools` a run also gets Bash, Write and Edit, with Python, the usual data packages
(`bot/code-requirements.txt`) and the open internet: the harness the skill has in Claude Code,
so a run can download a whole series and compute on it. A run reads pages written by strangers,
and a page can try to steer the code it writes, so the whole session runs in a box: Anthropic's
sandbox runtime, started by `bot/box/box.mjs` under rules from `bot/code_tools.py`. Not in the box:

- the model login. The session holds a stand-in; the real one is swapped in outside, only on
  requests to `api.anthropic.com` (or, on OpenRouter, to the relay on this machine), and there
  only as the whole login header: anywhere else a reply could repeat it to the run;
- every other credential, the checkout, the bot's journal, the files of the question's other runs;
- this machine's own services, its cloud host's, and private networks;
- `metaculus.com` in a test (dry) run, or the whole blind list in a blind one. A live run may
  read Metaculus; its brief says another forecast is evidence, not an answer to defer to.

A steered run can still waste the model allowance while it lasts. It cannot take anything away.
The box's packages (`bot/box/package-lock.json`) and the runs' Python packages
(`bot/code-requirements.txt`, built from `.in`) are locked by hash, and the bot's own Python never
loads the latter.

It needs Linux with bubblewrap, socat, ripgrep and node; `.github/actions/code-sandbox` sets up a
runner. Without them, or if the box does not start, the run keeps its read-only tools and
an ops alert says so: there is no unsandboxed fallback, and no forecast is lost. The trace
counts commands (`usage.bash`, `bash_failed`) and keeps the code and its output, clipped
(`calculations`).

Inside the box a run is in Claude Code's auto mode: a second model stops a command that looks
harmful, and nobody is asked. Of 103 commands from live runs, 23 of which the previous setup had
refused, it refused one: a deletion, which `CLAUDE_CODE_DISABLE_DANGEROUS_RM_TIMEOUT` then let it
judge and pass. A question the CLI still raises, as it does when auto mode has refused several
times in a row, is answered yes by a hook. Each run's refusals are counted (`usage.refused`): if
they stop being rare, `UNASKED` in `bot/code_tools.py` runs everything. The box holds either way.

`python bot/code_tools.py --selftest` tries every wall from the inside and checks that ordinary
commands are not refused. A stand-in plays the model (`bot/stub_model.py`), so it needs no login;
CI and `bot-test.yml` run it.

## Tiers and pooling

A tier says how many independent runs a question gets: `low` one, `medium` three (production),
`high` four — `--effort` picks it. Research depth does **not** vary by tier: `searches = 10`
and `min_sources = 3` everywhere.

Binaries pool with `geo_mean_odds`; numeric/discrete/date quantile-average their five
percentiles (in log space when the question has a `zero_point`) and the declared escape masses
when every run gave just five, and otherwise average the runs' curves (`curve_mean`); multiple choice takes a per-option geometric
mean, renormalized. Every pooled record also journals the per-run values (`raw_draws`,
`run_percentiles` / `run_escapes`, `run_probabilities`) and the single-run counterfactual
(`percentiles_run1` / `probabilities_run1`), so pooling stays a measurement:
`bench/analysis/pooled_vs_single.py` rebuilds both arms at resolution.

**Fact sharing** (`share_evidence`, on for `medium` and `high`): each run also writes a list of
sourced facts. Once all are done, each session is continued (`claude --resume`) with the facts the
others found, never their forecasts or reasoning, and answers once more. The second answers are
pooled as above. On 162 resolved questions this gained 1.4 points a question over pooling the first
answers (90% 0.6 to 2.4), for about $0.22 more each. A run whose second answer fails keeps its first;
if none works, the first pool is sent. The step is skipped near the deadline, over budget, or while
a new question behind this one would close first. A market-blind run is given no facts. Both rounds
are journaled (`*_phase1`, `pool_phase2`), and `bench/analysis/phase_pools.py` scores them.

Removed in v0.6.0, with the evidence: the reconciler that read every run and issued its own
number (no measurable gain over the pool on 136 binary and 187 continuous questions —
`bench/analysis/phase_pools.py`, which still scores the historical rows), the triage call
(229 of 232 scored questions landed on `medium` anyway) and the older shared-dossier path.

## Traces: what each run actually thought

The journal records what the bot forecast; the **trace** records what each run thought.
Every record names a `trace_path` — `traces/<record_id>.json`, relative to the journal
directory — holding one object per agent call:

```
stage / run_index / angle / model / cost_usd / seconds / ok
usage (turns, tokens, web_search, fetch_raw, bash)
calculations (code the run wrote and what it printed; only with --code-tools)
estimate (the run's OWN number, type-shaped) / reasoning / sources
validation_errors_first_attempt (only when a repair retry happened)
```

plus the pool, its spread, and what was finally submitted. Reasoning starts at a maximum of
6,000 characters. If the file needs to shrink to target 60 KB, `trace_text_cap` reports
the reduced limit. `calculations_omitted` counts calculation entries beyond the first 12.
A failed trace write raises an ops alert and leaves the journaled forecast intact.
The two automated publishing jobs check that existing traces and previous ledger entries
are unchanged. The privacy guard reports model-text redaction counts in the job summary.

## Workflows

- `.github/workflows/bot-test.yml` — manual dispatch, defaults to a dry run; use for the
  testing-area phase (set `dry_run: false` and the sandbox tournament id). Never commits.
- `.github/workflows/bot.yml` — the tournament workflow (hourly cron + manual dispatch;
  concurrency-guarded, never cancels an in-flight run). Commits the journal after each run
  behind the leak-guard *and* a secret-value guard; opens a GitHub issue on failure or
  when the run silently fell back to the metered provider. Requires repo secrets
  `METACULUS_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`, `LEAK_PATTERNS` (and optionally
  `OPENROUTER_API_KEY` for the fallback), plus the `TOURNAMENT_ID` repository variable —
  unioned with the workflow's own `EXTRA_TOURNAMENTS` env, the in-repo way to enter a
  round via pull request (the variable stays the master roster and kill switch).

`--tournament` is backstopped by `--discover` (on by default): before fetching questions,
the bot calls Metaculus's public `/projects/tournaments/` endpoint and unions in the slug
of any currently-active "FutureEval Bot Tournament" / "AI Forecasting Benchmark Tournament"
season, which closes the gap between Metaculus creating a new one (every January, May and
September) and someone remembering to update `TOURNAMENT_ID`. It only ever *adds* slugs —
a configured tournament is never dropped — and fails open: any API hiccup or shape change
prints a one-line warning and falls back to the configured list unchanged. `--no-discover`
restores the old byte-for-byte behavior, and `--post` backtests skip discovery entirely.

## Reading the human crowd (public questions)

Metaculus deliberately hides the human community prediction from **bot accounts** on all
public (non-tournament) questions — the API returns null aggregates to the bot token, and
the anonymous API / legacy api2 / download-data endpoints are all closed. Only bot
tournaments expose a (bot-)crowd to bots. If you want the human number for offline
analysis, `bot/crowd.py` reads it with a **personal-account** token in
`METACULUS_CP_TOKEN` — measurement only, by design never imported by `run_bot` and never
visible to the agent. For crowd-labeled benchmark questions that need no Metaculus access
at all, see `bench/` (ForecastBench freeze values + live Manifold/Polymarket prices).

## Outage alarm

`bot.yml`'s own "Alert on trouble" step only fires when a *step* fails — it can't see a
run that reports success while quietly doing nothing (on 2026-08-01 the bot went silent
for a day and missed 6 questions, unnoticed). `.github/workflows/journal-alarm.yml` is an
independent hourly tripwire for exactly that failure mode: `scripts/journal_alarm.py`
checks that the tournament workflow has had a recent *successful* run (via `gh run list`)
and, when there are open tournament questions, that `bot/journal/forecasts.jsonl` has a
recent Metaculus row — alarming (exit 1) if either check fails, which opens one
deduplicated "Bot alarm: journal silence" issue rather than paging on every tick.

## Resolutions overlay

`bench/sync_resolutions.py` writes `bot/journal/resolutions.jsonl` (append-only;
platform resolution, normalized outcome, our own spot peer / baseline scores, PIT under
our submitted CDF); the research run reads it for same-template prior facts
(`bot/priors.py`, record-only); `.github/workflows/resolution-sync.yml` runs it every 6
hours; `--readout` prints the season tables.

## Honesty rules

- The journal is append-only and public; runs commit it even when forecasts look bad.
- `--dry-run` records but never submits; there is no mode that submits without recording.
- Community prediction is captured **at forecast time** — that's the baseline the track record is
  judged against (see docs/evaluation.md).
