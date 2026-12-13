# Data sources

All sources are free. Polling: every 60 s by default, with conditional GET
(`ETag` / `If-Modified-Since`). If a server sends `Cache-Control: max-age`
longer than the interval, MERIDIAN waits for it (capped at 10 min).
User-Agent: `MERIDIAN/0.1 (personal news reader)`.

Headlines are stored locally for personal use only (git-ignored `data/`) and
never republished. Links go to the publisher.

Status checked on 2026-12-12. "Terms" still need reading on each site; until then, personal local use only.

| id | Outlet | URL | Terms (as far as found) | Interval | Status |
|---|---|---|---|---|---|
| ft_markets | FT | https://www.ft.com/markets?format=rss | Not yet verified; articles paywalled; we use headlines only | 60 s | ✅ OK |
| ft_economy | FT | https://www.ft.com/global-economy?format=rss | as above | 60 s | ✅ OK |
| ft_newsfeed | FT | https://www.ft.com/news-feed?format=rss | as above | 60 s | ✅ OK |
| cnbc_top | CNBC | https://www.cnbc.com/id/100003114/device/rss/rss.html (US Top News) | Not yet verified | 60 s | ✅ OK |
| cnbc_economy | CNBC | https://www.cnbc.com/id/20910258/device/rss/rss.html (Economy) | as above | 60 s | ✅ OK |
| cnbc_finance | CNBC | https://www.cnbc.com/id/10000664/device/rss/rss.html (Finance) | as above | 60 s | ✅ OK |
| cnbc_investing | CNBC | https://www.cnbc.com/id/15839069/device/rss/rss.html (Investing) | as above | 60 s | ✅ OK |
| financialjuice | FinancialJuice | https://www.financialjuice.com/feed.ashx?xy=rss | Not yet verified | 60 s | ✅ OK |
| finnhub_general | Finnhub | https://finnhub.io/api/v1/news?category=general | Free plan, key required; rate limit to verify on signup. Key sent as `X-Finnhub-Token` header | 60 s | ⏸ disabled (no key, owner's choice) |
| finnhub_forex | Finnhub | https://finnhub.io/api/v1/news?category=forex | as above | 60 s | ⏸ disabled (no key, owner's choice) |
| fed | Federal Reserve | https://www.federalreserve.gov/feeds/press_all.xml | US government work; to confirm | 60 s | ✅ OK |
| ecb | ECB | https://www.ecb.europa.eu/rss/press.html | Not yet verified | 60 s | ✅ OK |
| snb | SNB | https://www.snb.ch/public/rss/en/pressrel | Not yet verified | 60 s | ✅ OK (old path `/public/en/rss/pressrel` redirects here) |
| boe | Bank of England | https://www.bankofengland.co.uk/rss/news | Not yet verified | 60 s | ✅ OK |
| boj | Bank of Japan | https://www.boj.or.jp/en/rss/whatsnew.xml | Not yet verified ("what's new" covers all announcements) | 60 s | ✅ OK |
| boc | Bank of Canada | https://www.bankofcanada.ca/content_type/press-releases/feed/ | Not yet verified | 60 s | ✅ OK |
| rba | RBA | https://www.rba.gov.au/rss/rss-cb-media-releases.xml | Not yet verified | 60 s | ✅ OK (1 item at check time; it blocked another User-Agent with 403, keep an eye on it) |
| rbnz | RBNZ | https://www.rbnz.govt.nz/feeds/news | Not yet verified | 60 s | ✅ OK (~200 items, broad) |
| bea | US Bureau of Economic Analysis | https://apps.bea.gov/rss/rss.xml | US government work; to confirm | 60 s | ✅ OK |
| eia_press | US Energy Information Administration (press) | https://www.eia.gov/rss/press_rss.xml | US government work; to confirm | 60 s | ✅ OK |

Checked and not used (2026-12-12): BLS (403 to our User-Agent; BLS asks
automated clients for contact details, which we don't send), EIA "This Week in
Petroleum" RSS (stale), EIA weekly petroleum status (no RSS), US Treasury press
releases (no RSS found), Eurostat news feed (too noisy).

Not yet added (later steps): official bond-yield sources.

## Local model and alerts (step 4)

| id | What | URL | Terms | When | Status |
|---|---|---|---|---|---|
| ollama | Ollama, local model (default qwen2.5:3b, Apache 2.0) | http://127.0.0.1:11434 (this computer only; other hosts are refused) | Free, open source, runs locally | Once per signal story | ✅ OK (checked 2026-12-13) |
| telegram | Telegram Bot API (alerts out, nothing read) | https://api.telegram.org/bot…/sendMessage | Free | At most once per story ≥ 80 | ⏸ until `TELEGRAM_*` set in `.env` |

## Prices (price reaction, step 3)

| id | Provider | URL | Terms (as far as found) | Interval | Status |
|---|---|---|---|---|---|
| prices_yahoo | Yahoo Finance chart data (what yfinance wraps) | https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1m&range=5d | Unofficial, free, no key; personal use; delayed | Only when needed: once a minute, at most 12 tickers, only for tagged instruments of stories less than ~1 h old that could still reach the signal threshold; a ticker whose market looks closed is skipped for 15 min | ✅ OK (checked 2026-12-13) |

Checked 2026-12-13: 40 reaction tickers (the first ticker of each focus and
context instrument) all return 1-minute data. AUDUSD=X and NZDUSD=X come as
2-minute bars (handled). ^MOVE has only 15-minute bars, so it never gets a
5- or 30-minute reaction. ^V2TX (VSTOXX) returns 404 and was removed; yields
outside the US (DE, UK, JP ...) have no free intraday ticker. Linked groups
(baskets of stocks) are not used for reactions. Prices are shown as delayed.

## Events calendar sources

Fetched automatically (startup and daily, honest User-Agent, no redirects):

| Source | URL | Covers | Status (2026-12-12) |
|---|---|---|---|
| BEA release calendar (ICS) | https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics | US PCE, GDP advance | ✅ OK, UTC times |
| Eurostat euro indicators (ICS) | https://ec.europa.eu/eurostat/o/calendars/eventsIcal?theme=0&category=2 | EZ HICP flash/final, PPI, flash GDP | ✅ OK, dates only |
| TreasuryDirect upcoming auctions (JSON) | https://www.treasurydirect.gov/TA_WS/securities/upcoming?format=json&type=Note | US 10Y / 30Y auctions | ✅ OK (only auctions already announced) |

Read by hand into `config/events.yaml` (each event carries its own URL):
BLS, Census, Federal Reserve, StatCan, Bank of Canada, ONS, Bank of England,
ECB, SNB, Statistics Bureau of Japan, Bank of Japan, ABS, RBA, NBS. What could
not be read is listed in `DECISIONS.md` (2026-12-12).
