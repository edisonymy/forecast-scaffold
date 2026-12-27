# research.md — hunt the evidence that would change the number

Retrieval quality is the largest single scaffold gain measured; multi-source research is the
strongest correlate of tournament performance.

Use the host's search to discover sources. In the bot, open URLs with `fetch_raw`.
It chooses the reader. Try `links=true` to find downloads, `find` to locate a figure
or `render=true` for a missing script-built table. Use `fetch_raw(url="feeds", find="GDP")`
to locate a data feed. Adapt example URLs to the question's geography, dates and IDs.
Use `clicks` for up to three exact public navigation labels and `download` for the
final data button. When unavailable, use `links=true` or look for a publisher feed.
On hosts without `fetch_raw`, use the available page reader.
Verify the actual record and cite its URL. Two reads of one URL count as one source.

## Hunt for the RIGHT information

Before searching, write down: **what evidence would most change my estimate?** Search for that
first — not for general background. Typical decisive evidence: the current official status of the
thing (the already-resolved check), the base rate data for the reference class, the one leading
indicator that moves first.

Query discipline: expand the question into 2–4 searches — at least one aimed at **history** (past
instances, base rates: "how often has X happened since…") and one at the **present** (latest
status, recent news). At high tier run these as two explicit passes: the historical pass builds the
outside view *before* the current pass can anchor you on today's headlines.

## Source rules

- **At least two independent sources** for anything load-bearing. One source is usually not enough,
  and five copies of one wire story are still one source.
- **Primary first.** For a claim about an organization's product, policy, numbers: its own
  publication outranks news, which outranks aggregators, which outrank forums, which outrank model
  memory. Fetch the actual page when the claim is decisive; don't trust snippets.
- **Date-stamp everything.** Note each source's publication date; flag anything undatable. A true
  fact from before the last relevant change is a false fact now.
- **Never invent a base rate.** Search for published rates; if none exist, count instances yourself
  ("of the 14 similar cases since 2015, 3 resolved yes") and label it hand-built.
- **Numbers you'll compute with** (base rates, trends, denominators): prefer sources you can quote
  exactly; where the host provides code execution, download the full series or file behind the
  figure and compute from it (base rate, spread of past changes over the remaining horizon)
  instead of estimating in prose.

## Record these facts

Where the question has them, these four are cheap to look up and easy to skip. Each says what to
write down, never which way it should move the number — a wrong item costs tokens, not points.

- **Deciding-body calendar**: term dates, recesses, scheduled sessions, bulletin cadence. Record a
  found schedule as a fact; record a not-found schedule as "searched, absent" — nothing more.
- **Trend questions**: current level, current rate, the rate's own trajectory, one named
  regime-break candidate in each direction, and whether simple continuation exits the range
  by the deadline.
- **Any relevant market**: price, venue, liquidity/volume, timestamp of the last meaningful
  move — after checking the contract actually matches the question's resolution terms
  (threshold, deadline, source, fine print); a near-miss contract is evidence, not an anchor.
- **Named resolution source**: when it next updates relative to the deadline.
- **Series questions** (a level, price, index, count or poll with a history): the observed
  spread of past changes over windows the same length as the remaining horizon — its 10th-90th
  range over the last one to two years, naming the series and the window.
- **Event-in-window questions** (will X happen between two dates): out of the same-length
  windows in the last one to two years, how many contained an X — the count, the windows
  checked, and the source.

## Red-team your own draft

Once you have a tentative answer, deliberately search for **disconfirming** evidence — the query
you'd run if you believed the opposite. Then:

- **A contradiction inside your own evidence is the most valuable signal you have.** Resolve it —
  by scope (do the sources talk about different things?), recency (did the world change between
  them?), or authority (is one primary?) — and name the reconciliation. Never average two
  contradictory sources, and never conclude past an unresolved contradiction.
- **Coherence test:** does the conclusion square with the actors' incentives and the other facts?
  A conclusion that requires the world to be incoherent is usually the error.

## Leave provenance

Record `{n_searches, sources: [the load-bearing URLs]}` with the forecast, and capture any
crowd/market number **with its timestamp** the moment you see it (`--crowd-value`,
`--crowd-source`) — the crowd's value *at forecast time* is both an aggregation input and the
baseline your track record will be judged against.
