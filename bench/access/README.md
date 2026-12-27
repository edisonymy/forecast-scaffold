# Forecast source access · 27 December 2026

## Current public registry

Use the [active checks](cases.tsv) for public, read-only research without an account.
Some were added after the panel below was measured. That
[cleaned panel](public-2026-12-27.csv) of 205 covers 143 hosts. Its 181 unchanged
URLs, ten replacements and fourteen additions are documented separately from the
original panel. The [change log](changes-2026-12-27.tsv) lists all nine removals and
ten replacements. The old results remain available.

The later expansion keeps those measurements fixed. The Daily moved from a
404 at `tdy-eng.atom` to Statistics Canada's [All subjects feed](https://www150.statcan.gc.ca/n1/rss/dai-quo/0-eng.atom).
For a release, check the period as well as the publication date. In particular,
the UK unemployment CSV labels a three-month window by its middle month.
`feed:gdp-uk` gives quarterly growth and `feed:gdp-us` annualizes it.
The IFRC event list and DataHub CO₂ mirror are separate sources. A working
alternative never counts as a pass for the original URL.
The Canadian Atom feed worked in the hosted reader but returned HTTP 403
on a local network. Direct saves require a successful plain response.

| Public tests | URLs | Plain matches | Unified matches | Valid empty feeds |
|---|---:|---:|---:|---:|
| Pages and PDFs | 60 | 19 | 32 | 0 |
| Feeds | 145 | 130 | 132 | 2 |
| Total | 205 | 149 | 164 | 2 |

This run disabled Sharp's two extra link-preview identities. It retained the first
Sharp request and the browser. Eight additional matches came from Sharp, five
from Chromium and two from PDF extraction. Among the 133 feed shortcuts at
that time, 131 matched. The NOAA CO2 series and the Europe PMC hospital paper timed out.
Both returned records in the earlier panel. A valid RSS channel without items
and an empty active storm list were classified separately. Neither counts as an
article or a named storm. Performance and source availability vary by network.

The [targeted retest](no-agents-2026-12-27.csv) repeated the 13 original Sharp gains
with its extra identities disabled. Nine matched, eight via Sharp and FIFA via
Chromium. Two Reddit pages, Bloomberg and the FT missed. These runs happened at
different times. The comparison cannot isolate the effect of those identities.

### Keeping the panel useful

- Remove confirmed account or subscription requirements, retired routes and duplicate
  samples from the active list. Keep the public pages that experience intermittent
  network or rate-limit failures. The WTO API returned a missing subscription key
  error. The [WTO portal](https://apiportal.wto.org/) describes enrollment. The old
  US catalog API was replaced with a public listing because the [new API](https://resources.data.gov/catalog-api/)
  requires a key. The Canadian metadata call used an incompatible method in a GET
  reader. [StatCan documents POST](https://www.statcan.gc.ca/en/developers/wds/user-guide)
  for that request.
- Use a publisher's working endpoint and test the actual schema. Examples include
  the [USGS monitoring routes](https://volcanoes.usgs.gov/hans-public/api/volcano/)
  and [EPO feeds](https://www.epo.org/en/service-support/rss-feeds).
- A public page can return HTTP 401 to a client. The built-in browser showed
  Reuters and WSJ headlines and the Amazon book listing without a sign-in. These
  remain useful difficult cases. No access to subscriber articles is assumed.
- Never replace a failed page with an unrelated success in the same row. Alternatives
  such as Open Library for ISBN metadata or Google News for Reuters headlines are
  independent checks. They cannot establish Amazon pricing or full article access.
- When one probe raises unexpectedly, record `probe_error` and continue. Keep it
  in the denominator. Malformed panel definitions fail before any live requests.

## Earlier 200-URL experiment

The [local panel](local-2026-12-27.csv) covers 200 URLs on 144 hosts. Across both
panels, 474 distinct URLs on 379 hosts have at least one observation. The two
environments and measurement methods differ. Compare readers within a panel.

| Local panel | Checked | Plain matched | Unified matched | Added |
|---|---:|---:|---:|---:|
| Pages and PDFs | 52 | 13 | 29 | 16 |
| Data and research feeds | 148 | 117 | 120 | 3 |
| Total | 200 | 130 | 149 | 19 |

Sharp added 13 matches, Chromium added four, and two came from PDF extraction.
All 130 plain matches remained available. The list deliberately includes hard sites,
alternative endpoints and several old or invalid URLs. Its hit rate cannot predict
forecasts, general web coverage, or the percentage of sources accessible in production.

## What to use

Use WebSearch to discover sources. Open pages, files and feeds with the single
`fetch_raw` tool. Search the [tested shortcuts](../../bot/feeds.tsv) with
`fetch_raw(url="feeds", find="forecasting")`. Open a shortcut directly or adjust
its example URL. When a named source fails, record which source you actually used.
The first directory contained 117 shortcuts. Later ones were
each checked against a specific record or value.

| Research question | Examples to open | What to check |
|---|---|---|
| How have forecasts been evaluated? | `feed:ijforecast`, `feed:crossref`, `feed:openalex` | Read the study design. Citation counts and article metadata alone cannot validate a result. |
| Can I read the paper? | `feed:abstracts`, `feed:full-forecast`, `feed:arxiv`, `feed:arxiv-id` | The first returns abstracts. The second returned article body XML. arXiv feeds contain metadata and links. The [DeepAR PDF](https://arxiv.org/pdf/1704.04110) also yielded text. |
| Can I reproduce the estimate? | `feed:m4`, `feed:doi`, `feed:zenodo`, `feed:osf` | Check the version and license. These provide metadata or links. No full dataset download was counted as verified. |
| Was a paper corrected or retracted? | `feed:retractions`, `feed:citations` | Check the original DOI, the notice and its date. The sample contains recent notices and cannot clear an arbitrary paper. |
| What moved in the economy? | `feed:sofr`, `feed:fedfunds`, `feed:debt`, `feed:inflation-euro`, `feed:oilprice`, `feed:imf` | Check release dates, revisions, seasonal adjustment and whether a value is a projection. |
| Is there a current event signal? | `feed:quake`, `feed:gdacs`, `feed:metar`, `feed:swpc`, `feed:launch` | Use the observation or event time. An empty alert feed can reflect no qualifying events. |
| What if the dashboard is blocked? | `feed:trials`, `feed:bills`, `feed:arena`, `feed:steam`, `feed:kalshi`, `feed:bluesky` | Replace sample IDs, match the exact record and follow the question's source rules. Blind runs still filter denied hosts. |

The panel exercises public addresses without API keys. [Crossref](https://www.crossref.org/documentation/retrieve-metadata/rest-api/)
and [DataCite](https://support.datacite.org/docs/api) provide metadata interfaces. The
[OpenAlex usage guide](https://developers.openalex.org/how-to-use-the-api/rate-limits-and-authentication)
describes limits for keyless use. Redistributing full texts, datasets or feeds may
require separate permission. The snapshots contain measurements and URLs only.

## Gaps and retests

The [Sharp-disabled retest](without-sharp-2026-12-27.csv) covers the 13 original
successes attributed to Sharp, including the duplicate NFL endpoint since retired.
Plain reads matched none. The browser independently recovered FIFA, for 1/13.
This is a selected subset on a later pass. It cannot establish how many pages
would be lost across the full public registry.

- Both Reddit `r/news` and `r/space` returned post links through Sharp. Old Reddit
  did not pass. Amazon returned the requested book during an earlier smoke test.
  During the panel, local DNS returned a non-public benchmarking address for
  `www.amazon.com`. The test proxy refused it. Both book URLs remain disconnects.
- No confirmed response on 51 URLs. Twelve returned content without the required
  marker, four were empty, 24 had HTTP errors and eleven had transport failures.
  The failures include rate limits on Semantic Scholar and Kalshi's web page,
  a login response from Reuters and timeouts on two Europe PMC XML examples.
  The Kalshi event feed and another full-text Europe PMC article passed.
- [Two feed rechecks](retest-2026-12-27.csv) are separate. A DataCite search
  recovered, and a Europe PMC example timed out again. Primary results stay fixed.
  Direct DataCite DOI lookup passed independently.

## Method and reproduction

The original [GitHub runner experiment](https://github.com/edisonymy/forecast-scaffold/actions/runs/52112209699)
at `dd9fb3f` supplied [314 paired rows](runner-2026-12-27.csv) for 317 requested URLs.
The three without a paired log row are unmeasured. The runner looked for at least 600
characters without a recognized short verification page. Plain passed 218, Chromium 203
and either 236. Of those, 185 passed both, 33 only plain and 18 only Chromium. The other
78 failed both. The median times were 0.4 and 3.1 seconds. These are screening results.
A tiny JSON response can be useful and a long page can still be irrelevant.

The local panel used a disposable Linux container on the PC with an authenticated
loopback test proxy, public destinations only, fresh browser contexts and no personal
sessions. It included 181 cases and 19 additional checks, each measured once in
the recorded sample. An earlier diagnostic batch ran out of test proxy threads and
was excluded in its entirety. Other exploratory runs were used to correct query
parameters, test field paths and improve routing. The sample is for regression
testing and includes sources used in development.

[Cases](cases.tsv) have four tab-separated columns, name, kind, expected marker and
URL or shortcut. Plain and unified use the same initial download and redirects.
The new reader can make additional requests. JSON checks traverse a path to a
nonempty value, including zero. XML, text and page checks use tags or patterns.
Long feeds are checked against the complete in-memory response after verifying
the tool's first excerpt. Page markers cover only the first 60,000 characters.
The time column measures the pair including any fallback. No response bodies are
written out. A match does not establish freshness, accuracy or complete access.

From the repository root, render a searchable report without making any requests.

```sh
python bench/site_access.py --html site-access.html
```

For a live diagnostic, run the following from a disposable research environment
with no model credentials. Outside the box only the plain standard-library reader
is available. To measure all routes use the installed research Python, Chromium,
PDF utilities and Sharp in the authenticated research sandbox. Each command
below sends one batch. No model or forecast workflow is started.

```sh
python bench/site_access.py --live --no-preview-agents --only catalog > catalog.csv
python bench/site_access.py --live --no-preview-agents > fresh.csv
python bench/site_access.py --report fresh.csv --html fresh.html
```

Use `--only pages` or `--only feeds` to narrow a batch. For new sources, start with
the public endpoint and a concrete record marker. Keep negative examples when
they explain a coverage gap. Promote useful examples to the directory after a match.
