# data-sources.md — when a page refuses you, or shows no numbers

Try in this order: the plain page; the headless browser (`scripts/browse.py`), for pages that
build themselves with scripts; the publisher's own data address, below; an archived copy; another
publisher of the same figure. Say in your notes when you could not open the named source.

All of these answered without a key on 2026-12-27. Replace the parts in `<angle brackets>`. SEC and
Yahoo refuse plain `curl`: use the page-fetching tool.

| For | Address |
|---|---|
| US economic series | `https://fred.stlouisfed.org/graph/fredgraph.csv?id=<SERIES>` |
| BLS series | `https://api.bls.gov/publicAPI/v1/timeseries/data/<SERIES>` |
| US jobless claims | `https://oui.doleta.gov/unemploy/claims.asp`; Labor Department releases: `https://www.dol.gov/rss/releases.xml` |
| Federal Register, executive orders | `https://www.federalregister.gov/api/v1/documents.json?conditions[type][]=PRESDOCU` |
| Bills in Congress | `https://www.govinfo.gov/bulkdata/BILLSTATUS/<119>/<s>/BILLSTATUS-<119s4784>.xml` |
| Company filings | `https://data.sec.gov/submissions/CIK<10 digits>.json` |
| OECD | `https://sdmx.oecd.org/public/rest/` (SDMX) |
| EU Council press releases | `https://www.consilium.europa.eu/en/rss/pressreleases.ashx` |
| Brazil, IBGE (refuses at times) | `https://servicodados.ibge.gov.br/api/v3/agregados/<table>/periodos/-12/variaveis/<id>?localidades=N1[all]` |
| US Treasury yields | `https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/<2026>/all?type=daily_treasury_yield_curve&field_tdr_date_value=<2026>&page&_format=csv` |
| VIX | `https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv` |
| Clinical trials | `https://clinicaltrials.gov/api/v2/studies/<NCT number>` |
| US nonprofits | `https://projects.propublica.org/nonprofits/api/v2/organizations/<EIN>.json` |
| Prices of shares, indices, futures, currencies | `https://query1.finance.yahoo.com/v8/finance/chart/<SYMBOL>?range=1y&interval=1d` |
| Prediction markets | Kalshi `https://api.elections.kalshi.com/trade-api/v2/events?status=open`; Polymarket `https://gamma-api.polymarket.com/markets`; Manifold `https://api.manifold.markets/v0/search-markets?term=<words>`; PredictIt `https://www.predictit.org/api/marketdata/all/` |
| AI model rankings (LMArena) | `https://datasets-server.huggingface.co/first-rows?dataset=lmarena-ai/leaderboard-dataset&config=text&split=latest` |
| Steam players | `https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/?appid=<ID>` |
| YouTube channel, latest videos and views | `https://www.youtube.com/feeds/videos.xml?channel_id=<ID>` |
| Bluesky account | `https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?actor=<handle>` |
| Truth Social, Trump's posts | `https://www.trumpstruth.org/search` |
| Wikipedia page views | `https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/<Page>/daily/<YYYYMMDD>/<YYYYMMDD>` |
| Headlines, any site | `https://news.google.com/rss/search?q=<words>+site:<reuters.com>+when:7d` |
| Headlines, one paper | NYT `https://rss.nytimes.com/services/xml/rss/nyt/World.xml`; Bloomberg `https://feeds.bloomberg.com/markets/news.rss`; FT `https://www.ft.com/world?format=rss`; WSJ `https://feeds.content.dowjones.io/public/rss/RSSWorldNews` |
| Archived copy of a page | `https://web.archive.org/web/2026id_/<address>` (slow; one request at a time) |

These refused every route tried: X, Reddit, Instagram, TikTok, Investing.com, MarketWatch,
Barchart, Seeking Alpha, CME, IMDb, Betfair, Transfermarkt. Look for the same figure elsewhere
instead of retrying.
