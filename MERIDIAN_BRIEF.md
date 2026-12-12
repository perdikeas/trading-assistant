# MERIDIAN — Build brief (v1: news-first)

You are building MERIDIAN, a personal market-news assistant for one discretionary trader (demo CFD account, Switzerland). Work in small steps. After each step, stop, show me how to run it, and wait for my feedback before starting the next.

> ## ⚠ NON-NEGOTIABLE: SECURITY AND ZERO COST
>
> This repository will be **public on GitHub**. The public version must be **absolutely safe**:
>
> - **No secrets.** No API keys, tokens, passwords or chat IDs, anywhere, ever: not in code, config, tests, docs, commit messages, logs, screenshots or git history.
> - **No personal data.** Not my name, address, account details, file paths with my username, my feedback or my database.
> - **Nothing that can cost me money.** Everything in this project is free: no paid APIs, no credits, no trials that need a card, no cloud services.
> - **Nothing that can cause me any other trouble.** No republished copyrighted content, and nothing that exposes my computer to the internet.
>
> **Be paranoid and think adversarially.** Assume a hostile stranger will read every file and every commit in the history, looking for anything to abuse. Every step ends with the pre-push security checks in section 2b, and **nothing is pushed until I explicitly confirm.** If you are ever unsure whether something is safe, treat it as unsafe, stop and ask me.
>
> This rule overrides every other instruction in this brief, including speed, convenience and features.

## 1. What it does

MERIDIAN watches free news feeds and shows me, within about a minute, only the headlines that matter for the instruments I trade, with one line on why each one matters. Everything else stays out of the way.

The main measure of success is signal-to-noise. Opening the app should take 30 seconds and leave me calmer, not overloaded. When nothing important is happening, the app should say so.

**In v1:** news ingestion, deduplication, instrument tagging, importance scoring, price reaction check, "why it matters" line, one-page interface, optional phone alerts, next-event countdown.

**Not in v1:** trade journal, broker connection, order execution, charts with indicators, backtesting, paid data. These may come later. Don't build them now.

## 2. Rules

- **Everything free.** Free sources, free tools, a local model. No paid APIs, no credits, no trials that need a card. See section 2b.
- **Personal use.** Poll each feed politely (default every 60 seconds, respecting caching headers).
- **Verify sources.** Check that each source works and record it in `DATA_SOURCES.md`: URL, terms of use as far as you can find them, polling interval, status.
- **Never invent anything.** No made-up headlines, prices or numbers. If a source or price is unavailable, show that clearly.
- **Label data honestly.** Prices from yfinance are delayed; label them as delayed.
- **Times.** Store in UTC; display in Europe/Zurich.
- **Keep it simple.** Add a dependency only when it clearly saves work.
- **Secrets** go in `.env`, never in code.
- **Tests and docs.** Write unit tests for deduplication, tagging, scoring and time conversion. Keep `README.md` (setup and run) and `DECISIONS.md` (short log of choices) up to date.

## 2b. Public repository, secrets and cost (highest priority)

This project will be a public GitHub repository. Treat secrecy and cost as the most important rules in this brief. They override convenience and speed.

**Mindset: be paranoid and think like an attacker.** Assume that anything pushed to GitHub is copied by bots within minutes and can never be fully deleted, even from old commits. Before every commit and push, ask: "If a stranger read every file and every line of history in this repo, could they use my keys, read my data or cost me anything?" If the answer is anything but a confident no, stop and tell me.

### Everything free

- The whole app must run at zero cost: free RSS feeds, free Finnhub plan, yfinance, a local Ollama model for the "why it matters" line, and a free Telegram bot.
- No paid API keys, no prepaid credits, no free trials that require a card, no cloud hosting.
- If something seems to need a paid service, don't add it. Tell me, and propose a free alternative or drop the feature.

### Rules for the repo

1. **Keys only in `.env`.** `.env` is listed in `.gitignore` *before the first commit*. Never put a key in code, config files, tests, docs, commit messages or example output.
2. **`.env.example`.** Commit one with the variable names and empty values, so others know what to fill in: `FINNHUB_API_KEY=`, `TELEGRAM_BOT_TOKEN=`, `TELEGRAM_CHAT_ID=`.
3. **GitHub protection.** Tell me to turn on secret scanning and push protection in the repository settings before the first push. They are free for public repos and block most accidental key pushes. Remind me again if you can't confirm they're on.
4. **Don't commit data.** The database, logs and cached headlines stay out of git. They hold my feedback and copies of FT, CNBC and other publishers' content that must not be republished. `.gitignore` must also exclude `data/`, cache folders, `*.db`, `*.sqlite`, `*.log` and downloaded model files.
5. **Home network only.** Never expose the app to the internet: no port forwarding, no tunnels, no public hosting. Document this clearly in the README.

### Automatic safeguards (set up in step 1, before the first commit)

- Install a **pre-commit hook** that runs `gitleaks` on every commit and blocks it if anything looks like a secret.
- Never use `git add .` or `git add -A`. Add files explicitly by name, and review each one.
- No GitHub Actions or other CI that needs secrets. If CI is ever added, it must work without any keys.
- No personal data in the repo. The Telegram chat ID, my name, my address and local file paths belong only in `.env` or local config that git ignores.

### Check before every push

Run these checks at the end of each build step, before any commit is pushed. Show me the results, and push only after I confirm.

- `git status` and the full staged diff: is there anything unexpected?
- A secret scan of the staged changes **and the full history** with a free tool such as `gitleaks`.
- Confirm that `.env`, the database, logs and data folders are ignored, e.g. with `git check-ignore -v .env`.
- Search the code for anything that looks like a key or token, and for any hard-coded personal data (names, chat IDs, file paths with my username).
- Confirm that no log line, error message or UI element prints a secret.

### If a secret ever leaks

Stop immediately and tell me. I revoke the key in that service's dashboard and create a new one. Deleting the commit is not enough. Document this procedure in the README.

## 3. Instruments and drivers

Put the universe in `config/instruments.yaml` so I can edit it without touching code. Each entry has a name, group, tier, price ticker(s), keywords, and linked parent instruments where relevant.

Tickers below are starting points. **Verify every ticker** returns data, record any that don't in `DECISIONS.md`, and propose a free replacement. Keywords are a starting point; extend them sensibly.

### Tiers (this keeps the app calm)

The universe is large, but the screen must not be. Every instrument has a tier:

- **Focus:** what I trade. Shown in the top bar, eligible for phone alerts, gets its own filter button.
- **Context:** shown only when a story is tagged with it, and inside the expandable "Markets" panel. No alerts unless I promote it to focus.
- **Linked:** single stocks and ETFs attached to a parent (e.g. Exxon → crude). Used to tag news and to show "related moves" under a story about the parent. Never in the top bar; no alerts.

Default focus list: US100, US500, GER40, gold, WTI crude, EUR/USD, USD/JPY, USD/CHF, US 10Y yield. Everything else starts as context or linked.

### Indices

| Instrument | Ticker | Keywords |
|---|---|---|
| US100 (Nasdaq-100) | NQ=F | Fed, FOMC, Warsh, rate cut/hike, CPI, PCE, payrolls/NFP, Treasury yields, Nvidia, Microsoft, Apple, Amazon, Meta, Alphabet, Broadcom, Tesla, tech stocks, AI capex, Nasdaq, tariffs |
| US500 (S&P 500) | ES=F | Fed, FOMC, CPI, PCE, NFP, ISM, retail sales, earnings season, S&P 500, recession, tariffs |
| US30 (Dow) | YM=F | Dow, industrials, Boeing, Caterpillar, Goldman Sachs, UnitedHealth, Fed, US macro |
| GER40 (DAX) | ^GDAXI | ECB, Lagarde, German inflation, Ifo, ZEW, PMI, DAX, German economy, German budget |
| EU50 (Euro Stoxx 50) | ^STOXX50E | ECB, Eurozone inflation, Eurozone PMI, Euro Stoxx, European banks, ASML, LVMH, SAP |
| FRA40 (CAC 40) | ^FCHI | France, French budget, French politics, OAT, CAC, LVMH, luxury |
| UK100 (FTSE 100) | ^FTSE | BoE, UK inflation, FTSE, miners, Shell, BP, gilts, UK budget |
| SMI (Swiss) | ^SSMI | SNB, Swiss franc, Nestlé, Novartis, Roche, UBS, Swiss economy |
| ITA40 (FTSE MIB) | FTSEMIB.MI | Italy, BTP, Italian banks, Italian budget |
| ESP35 (IBEX 35) | ^IBEX | Spain, Spanish banks, Santander, BBVA |
| JPN225 (Nikkei 225) | ^N225 | BoJ, Ueda, yen, Nikkei, Japanese exporters, Toyota, SoftBank, Tokyo Electron |
| VIX | ^VIX | VIX, volatility, risk-off, sell-off, market stress (context gauge, not traded) |

### Commodities

| Instrument | Ticker | Keywords |
|---|---|---|
| Gold | GC=F | gold, bullion, real yields, dollar, inflation, geopolitics, war, central bank buying, safe haven |
| Silver | SI=F | silver, precious metals, solar demand, industrial metals, gold |
| WTI crude | CL=F | oil, crude, WTI, OPEC, OPEC+, Saudi, EIA inventories, API inventories, shale, refinery, Strait of Hormuz, Iran, Russia sanctions |
| Brent crude | BZ=F | Brent, oil, OPEC+, North Sea, Middle East, shipping, Red Sea, sanctions |
| Copper | HG=F | copper, China demand, China PMI, Chile, Peru, mine supply, electrification, grid, data centres, tariffs on metals |

### FX and crypto

| Instrument | Ticker | Keywords |
|---|---|---|
| EUR/USD | EURUSD=X | ECB, Lagarde, Fed, euro, Eurozone CPI, US CPI, NFP, dollar |
| GBP/USD | GBPUSD=X | BoE, Bailey, UK inflation, UK jobs, sterling, pound, gilts |
| USD/JPY | JPY=X | BoJ, Ueda, yen, intervention, Japanese Ministry of Finance, US yields, JGB |
| USD/CHF | CHF=X | SNB, Swiss franc, Swiss inflation, safe haven |
| USD/CAD | CAD=X | BoC, Canadian dollar, loonie, Canadian jobs, oil, tariffs on Canada |
| AUD/USD | AUDUSD=X | RBA, Australian dollar, Aussie, China data, iron ore, copper |
| NZD/USD | NZDUSD=X | RBNZ, New Zealand dollar, kiwi, dairy prices, China data |
| Bitcoin | BTC-USD | Bitcoin, crypto, ETF flows, SEC, stablecoin, risk sentiment |

### Government bond yields

Yields are context for almost everything, and news about them is high priority. Free intraday yields exist only for a few US maturities, so most of these will be **end of day** from official sources. Label each yield with its source and freshness.

| Yield | Suggested free source (verify) | Keywords |
|---|---|---|
| US 2Y, 5Y, 10Y, 20Y, 30Y | US Treasury daily par yield curve (official, end of day). Delayed intraday for 5Y, 10Y and 30Y via yfinance `^FVX`, `^TNX`, `^TYX` | Treasuries, yields, auction, Fed, Warsh, deficit, Treasury refunding, term premium |
| Canada 2Y, 10Y | Bank of Canada Valet API (official, daily) | Canadian bonds, BoC |
| Germany 2Y, 10Y (Bund) | Bundesbank or ECB Data Portal (official, daily) | Bund, German bonds, German budget, debt brake |
| France 10Y (OAT) | Banque de France or ECB Data Portal (daily) | OAT, French bonds, French budget, rating agencies |
| Italy 10Y (BTP) | ECB Data Portal or Banca d'Italia (daily) | BTP, Italian bonds, spread |
| UK 2Y, 10Y (gilts) | Bank of England statistical database (official, daily) | gilts, UK bonds, DMO, UK budget |
| Switzerland 10Y | SNB data portal (official, daily) | Swiss bonds, Confederation bonds, SNB |
| Japan 2Y, 10Y, 30Y (JGB) | Japanese Ministry of Finance daily JGB yields (official) | JGB, BoJ, yield curve control, Japanese bonds |

**Derived values** (computed in code, no extra source):

- US 2s10s curve (10Y minus 2Y);
- Bund–OAT and Bund–BTP spreads (European stress gauges);
- US–Germany and US–Japan 10Y spreads (drivers of EUR/USD and USD/JPY).

### Linked stocks and ETFs (tier: linked)

Each has a parent instrument. Tag news by company name and ticker. Under a story about the parent, show the linked group's move as one line, e.g. "Oil producers +1.8%, airlines −2.1%".

| Parent | Group | Tickers |
|---|---|---|
| Crude (WTI/Brent) | Oil producers | XOM, CVX, SHEL, BP, TTE, XLE (sector ETF) |
| Crude (WTI/Brent) | Airlines (inverse to oil) | DAL, UAL, LHA.DE, AF.PA, JETS (ETF) |
| Gold | Miners and royalty companies | NEM, AEM, FNV, WPM, GDX (large miners ETF), GDXJ (junior miners ETF) |
| Silver | Silver miners | PAAS, AG, HL, SIL (ETF), SILJ (junior ETF) |
| Copper | Copper miners | FCX, SCCO, BHP, COPX (ETF) |
| Copper and US100 | AI, semiconductors and data centres | NVDA, AVGO, TSM, ASML, AMD, MSFT, AMZN, GOOGL, META, VRT, ETN, SMH (semis ETF) |
| US100 | Mega-cap tech | AAPL, MSFT, NVDA, AMZN, META, GOOGL, TSLA |

Note on the AI group: copper demand from data centres and grids is a real theme, but these stocks move mainly on AI spending and earnings, not on the copper price. Link them to both US100 and copper, and don't treat copper moves as a signal for them.

### Extra context gauges (tier: context)

| Gauge | Ticker | Why |
|---|---|---|
| US Dollar Index | DX-Y.NYB | Drives gold, FX and commodities |
| MOVE index (bond volatility) | ^MOVE | Bond-market stress; verify availability |
| VSTOXX (European volatility) | ^V2TX | European VIX; verify availability |
| EUR/CHF | EURCHF=X | Key for SNB policy and CHF moves |
| Natural gas | NG=F | European energy shocks feed into DAX and EUR |

### Further recommended instruments (tier: context)

| Instrument | Ticker (verify) | Why |
|---|---|---|
| US Russell 2000 | RTY=F | Small caps; most sensitive US index to rates and the US economy |
| Hang Seng (Hong Kong) | ^HSI | China sentiment; feeds copper, AUD, NZD and European luxury |
| CSI 300 (China) | 000300.SS | Mainland China equities; China stimulus news |
| ASX 200 (Australia) | ^AXJO | Pairs with AUD/USD, miners and iron ore |
| KOSPI (South Korea) | ^KS11 | Semiconductors (Samsung, SK Hynix); AI cycle |
| Platinum | PL=F | Precious and industrial metal; moves with gold and silver |
| Ethereum | ETH-USD | Second crypto gauge next to Bitcoin |
| US 3-month T-bill yield | ^IRX | Front-end rate expectations |
| Australia 10Y yield | RBA statistical tables (official, daily) | Pairs with AUD/USD |
| New Zealand 10Y yield | RBNZ statistical tables (official, daily) | Pairs with NZD/USD |

### Further linked stocks and ETFs (tier: linked)

| Parent | Group | Tickers |
|---|---|---|
| AI and data centres | Power for data centres (utilities, nuclear, uranium) | CEG, VST, CCJ, URA (uranium ETF) |
| Platinum | Platinum miners and ETF | SBSW, PPLT (ETF) |
| Bitcoin | Crypto-linked stocks | COIN, MSTR |

Topics that touch several instruments (US CPI, FOMC, OPEC and so on) should tag all of them, plus the relevant yields.

## 4. Sources (one adapter each)

| Source | Notes |
|---|---|
| FT | RSS: `https://www.ft.com/markets?format=rss`, `https://www.ft.com/global-economy?format=rss`, `https://www.ft.com/news-feed?format=rss`. Headlines only; articles are paywalled. |
| CNBC | RSS: start with `https://www.cnbc.com/id/100003114/device/rss/rss.html`. Find and verify CNBC's markets and economy feeds. |
| FinancialJuice | Find its official public RSS feed and verify it. |
| Finnhub | Free API key (in `.env`). Use the general and forex market news categories. |
| Central banks | Official press-release RSS feeds of the Fed, ECB, SNB, BoE, BoJ, BoC, RBA and RBNZ. Find and verify the URLs. |
| Bond yields | The official sources listed in section 3, fetched once a day after each market's close (plus the delayed intraday US yields). Prices and yields are a separate adapter from news. |

Each adapter returns the same structure: source, title, summary (if any), URL, published time, fetched time.

## 5. Pipeline

Every new headline goes through these steps, in order.

1. **Store.** Save the headline. Skip exact duplicates (same URL or same title from the same source).
2. **Deduplicate into stories.**
   - Embed the title (plus summary if short) with a local sentence-transformers model, e.g. `all-MiniLM-L6-v2`.
   - Attach the headline to an existing story if cosine similarity is at least 0.85 (configurable) against any story from the last 12 hours. Otherwise start a new story.
   - **Number guard:** never merge two headlines that contain different numbers for the same thing (e.g. "CPI 2.9%" vs "CPI 3.1%").
   - A story keeps its first-seen time, its list of sources and its headline count.
3. **Tag instruments.** Use keyword rules from `instruments.yaml` first. If nothing matches, compare the story's embedding with each instrument's driver description and tag it if the similarity is high enough. A story can have several tags or none; untagged stories go to "all headlines" only.
4. **Score importance (0–100).** A weighted sum of these parts, each 0–1, with weights in `config/scoring.yaml`:
   - **Source tier:** central banks and official sources = 1.0; FT, CNBC, FinancialJuice = 0.7; others = 0.5.
   - **Topic:** central-bank decisions or statements, major data releases, OPEC decisions, war or sanctions, tariffs = high; earnings of the listed mega-caps = medium; opinion, previews, "stocks to watch" = low.
   - **Novelty:** a new story scores high; a repeat of something already shown scores low.
   - **Velocity:** number of distinct sources within 15 minutes of first seen.
   - **Price reaction:** absolute move of each tagged instrument 5 and 30 minutes after first seen, divided by that instrument's typical move over the same window (from recent 1-minute data). Fill this in as the data arrives and re-score the story.
5. **Threshold.** Stories at 60 or above (configurable) appear in the signal feed. Stories at 80 or above trigger a phone alert, if alerts are on.
6. **"Why it matters."** For stories in the signal feed, ask an LLM for one line of at most 20 words describing the likely channel to the tagged instruments, e.g. "Hotter CPI → higher yields → pressure on US100, support for USD."
   - Use a free local model through Ollama only, e.g. a small Llama, Qwen or Mistral model that runs well on my PC. No paid LLM APIs.
   - The line must not contain numbers that aren't in the headline. Label it as interpretation in the UI.
   - If no LLM is available, skip the line. Everything else still works.
7. **Feedback.** Each story in the feed has "useful" and "noise" buttons. Store the clicks. Show me a simple weekly summary of which sources and topics I marked as noise, so I can adjust weights and the threshold.

## 6. Interface (one page)

Serve a single page from the back end. Keep the front end simple: server-rendered HTML with a small amount of JavaScript, live updates via server-sent events. It must read well on a phone.

- **Top bar:** Zurich time; next high-impact event with a countdown; **focus** instruments only, each with its change today (labelled as delayed or end of day).
- **Markets panel:** collapsed by default. Groups (indices, commodities, FX and crypto, yields, linked stocks), each a compact table of name, last value, change and freshness. Yields show the change in basis points.
- **Signal feed:** newest first. Each row shows:
  - time first seen;
  - instrument tags;
  - headline (linked to the source);
  - source count;
  - the "why it matters" line;
  - price move since first seen for each tagged instrument;
  - useful and noise buttons.
- **Filter:** tap an instrument tag to filter the feed to it.
- **Empty state:** "Nothing important in the last N hours."
- **All headlines:** a collapsed section, closed by default, with everything that didn't pass the threshold.
- **Status:** a small footer showing each source's status (last successful fetch, errors).

**Look:** dark charcoal background, light-grey readable text, one accent colour. Green and red only for price moves. No decoration.

## 7. Events

`config/events.yaml` is a list of scheduled high-impact events that I can edit. Each has a name, time (UTC) and tagged instruments. Seed it with the next four weeks of FOMC, ECB, SNB, BoE, BoJ, BoC, RBA and RBNZ meetings, major US Treasury auctions (10Y and 30Y), US CPI, US NFP and US PCE, using official calendars. If you can't verify a date, leave it out and list it in `DECISIONS.md`. The top bar shows the next one.

## 8. Alerts (optional)

Telegram bot: the token and chat ID go in `.env`. Send one message per story at or above the alert threshold, only for tagged instruments, with the headline, tags, "why it matters" and a link. Add a quiet-hours setting (default 23:00–07:00).

## 9. Tech

- **Language and server:** Python 3.12, FastAPI, Uvicorn
- **Storage:** SQLite, with tables for sources, headlines, stories, story_instruments, price_reactions and feedback
- **Scheduling:** APScheduler
- **Fetching and parsing:** httpx, feedparser
- **Embeddings and prices:** sentence-transformers, yfinance
- **Launch:** a single command, e.g. `python -m meridian`, then open `http://localhost:8000`. It must also be reachable from my phone on the home network.

## 10. Build order

Do these one at a time. Each step is done when the stated condition is met.

1. **Raw feed.** Project skeleton, all source adapters, polling, storage, a page listing every headline newest first, source status footer. *Done when:* headlines from every working source appear live, and a failing source shows as failing without breaking the rest.
2. **Stories and tags.** Deduplication and instrument tagging, plus instrument filter buttons. *Done when:* the same news from several outlets shows as one story with a source count, and tags look sensible on a day of real headlines. Include tests.
3. **Scoring and price reaction.** Importance score, threshold, price-reaction check, the signal feed vs "all headlines" split, feedback buttons. *Done when:* a normal day yields roughly 5–15 signal stories.
4. **"Why it matters" and alerts.** Local Ollama line; Telegram alerts with quiet hours.
5. **Top bar, events and markets panel.** Countdown, events file, focus strip, collapsed markets panel with yields and derived spreads.

## 11. Start now

Begin with step 1.

1. Before writing any other code, set up `.gitignore`, `.env.example` and the gitleaks pre-commit hook (section 2b), and remind me to turn on GitHub secret scanning and push protection.
2. Give me a five-line plan for the step.
3. Build it and run it.
4. Run the pre-push checks from section 2b.
5. Tell me:
    - how to start it;
    - what works;
    - which sources failed and why;
    - the results of the pre-push checks;
    - what you'd do next.

Don't push until I confirm.
