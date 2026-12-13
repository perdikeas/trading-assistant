# Decisions

## 2026-12-12 — Step 1

- **Dependencies:** FastAPI, Uvicorn, httpx, feedparser, APScheduler 3.x,
  PyYAML (config files), Jinja2 (server-rendered page with auto-escaping, so
  untrusted headlines can't inject HTML), pytest. No `python-dotenv`: a
  10-line loader in `config.py` does the job.
- **Bind address:** `127.0.0.1` by default; phone access is opt-in via
  `MERIDIAN_HOST=0.0.0.0` in `.env`. Safer if the laptop joins an untrusted
  Wi-Fi.
- **Finnhub key** is sent as an HTTP header, not a URL query parameter, so it
  can't end up in logs or error messages. Error messages are reduced to
  "HTTP 403" / "timeout" etc., never the URL. The httpx logger is set to
  WARNING.
- **Page hardening:** strict Content-Security-Policy (no inline script), links
  only if `http(s)`, live rows built with `textContent`.
- **Pre-commit hook** lives in `.githooks/` (tracked), enabled with
  `git config core.hooksPath .githooks`. No pre-commit framework dependency.
  Fails closed if gitleaks is missing; also refuses `.env`, `*.db`, `*.log`,
  `data/`.
- **gitleaks** 8.30.1 installed from the official GitHub release with a verified
  checksum, into `~/.local/bin`.
- **Claude Code settings** moved from the repo root to `.claude/settings.json`,
  where Claude Code actually reads them.
- **Exact duplicates:** same URL, or same outlet and same title (case and
  whitespace ignored). CNBC feeds overlap; the URL check handles it.
- **Display time** = feed's published time, unless it is missing or in the
  future, then the time we first fetched it.
- **RBA:** the feed answers our honest User-Agent but returned 403 to another
  one during checks. We don't spoof browsers; if it starts failing, it shows
  as failing.
- **Git identity:** commits use the owner's real name and email (owner's
  explicit choice, 2026-12-12).

- **Repo made public** 2026-12-12; secret scanning and push protection
  enabled via the GitHub API and confirmed.
- **Finnhub disabled** (owner's choice: no key, free key-less sources only).
  Adapter and tests kept; re-enable in `config/sources.yaml`.

- **Development workflow:** TDD for pure logic, a testing agent after coding,
  a reviewing agent before each significant push; target >= 95 % line coverage
  with branch coverage reported (now 100 % / 100 %).

### Fixes from the step 1 review (2026-12-12)

- **Same-title duplicates only within 48 h.** A permanent "same outlet + same
  title" block would have hidden recurring central-bank headlines ("Federal
  Reserve issues FOMC statement") forever. URL duplicates are still skipped
  forever. Old databases are migrated automatically. Near-duplicates across
  outlets and wordings are step 2 (stories): a repeat must never show as new.
- **Pre-push script** scans a copy of exactly the publishable files (gitleaks
  `dir` takes one path; passing many silently scanned the whole folder,
  `.env` included), searches history too, and fails if the GitHub API check
  fails.
- **Extra gitleaks rule** for Telegram chat IDs (`.gitleaks.toml`). Home
  paths are checked by grep in the hook and script, because gitleaks 8.30.1
  drops a custom path rule when its default rules are loaded.
- **Hook** reads staged names NUL-separated and unquoted (non-ASCII names
  slipped past) and blocks the same file types `.gitignore` does.
- **Finnhub requests never follow redirects** (the key header would be
  forwarded).
- **Host header allow-list** (DNS rebinding); warning when bound to `0.0.0.0`;
  README recommends the LAN address.
- **Live stream:** max 20 connections; headline events carry `id:` and missed
  ones are replayed from `Last-Event-ID` / `?after=`.
- **Robustness:** RSS body streamed with a 5 MB cap; HTML pages served as
  feeds are errors, not "OK with 0 items"; only real-looking tags are stripped
  (plain-text "EUR/USD < 1.10" stays intact); bad Finnhub rows are skipped;
  parsing runs off the event loop.
- **Politeness:** exponential backoff for failing sources (2x, 4x ... capped
  at 30 min) and `Retry-After` honoured.
- Removed sources disappear from the footer; shutdown waits for running polls;
  `.env` loader handles `export` and inline comments.

### Fixes from the second review (2026-12-12)

- **48 h title window counts from the last time a title was seen** (new
  `last_seen` column), so an item that stays in a feed with a changing URL
  never comes back as new.
- **Stream replay after a long gap sends the newest 300**, not the oldest.
- Subscriber slot taken inside the stream generator (no leaks); the page
  reconnects by itself after a refused stream; non-ASCII digits rejected;
  shutdown cancels polls that outlive the 5 s wait; migration rolls back on
  failure.
- **Pre-push script:** case-insensitive key search (catches
  `FINNHUB_API_KEY=...`), literal email search, placeholders filtered by value
  not by line, symlinks never followed when copying files to scan.
- **Hook:** blocks any staged file that `.gitignore` ignores (even with
  `git add -f`), plus JSON-escaped Windows paths.
- Not changed (owner's decision): commits keep the owner's real name and
  email. Don't enable GitHub's "block pushes that expose my email", or pushes
  will be refused.

## 2026-12-12 — Step 2: stories (repeats are never new)

- **One row per story.** Every new headline is compared with the stories of
  the last 12 hours. Cosine similarity alone failed on real headlines (true
  repeats scored 0.50–0.93, unrelated pairs up to 0.72), so a headline joins a
  story when: cosine ≥ 0.85; or 0.5·cosine + 0.5·rare-word overlap ≥ 0.55; or
  it shares ≥ 2 rare words with cosine ≥ 0.5. Different stated values
  (CPI 2.9% vs 3.1%) never merge. Outlet tags ("FinancialJuice:", "- FT") are
  removed first. Thresholds live in `config/matching.yaml`.
- **First run on 691 stored headlines:** 617 stories, 38 with repeats, 9 across
  outlets. Merges are "developing story" style: separate updates on one event
  (e.g. successive Houthi strike claims, several quotes from one Fed speaker)
  join one row; all headlines stay visible in it. Plain counts (deaths,
  injured) are not treated as conflicting values.
- **Repeats update the row in place** (source count, headline list); they are
  never shown or announced as new.
- **Model:** sentence-transformers all-MiniLM-L6-v2 on CPU, downloaded once to
  `models/` (git-ignored), telemetry off. Fallback: a word-hashing embedder,
  logged. **Dependencies added:** numpy, torch (CPU build), sentence-transformers
  — the model needs them; ~1.2 GB installed.
- **Tags:** keyword rules from `config/instruments.yaml`; only when no keyword
  matches, the nearest instrument descriptions by embedding (≥ 0.45, max 2).
  Keyword tags hide embedding tags. Tickers in instruments.yaml are not yet
  verified (step 3).
- **If the story step fails**, the raw headline is sent instead and the
  headline is filed on the next run (nothing is lost). If the model fails to
  start, the app runs in plain-headline mode and logs why.
- **Review fixes (2026-12-12):** a new story and its first headline are written
  in one transaction (no empty stories; old ones are removed at start-up); live
  events go out in id order; test headlines rewritten as clearly fictional text
  (no fetched headlines in the repo); the events error on the page is generic,
  details are only in the log; the countdown asks the server for the next event
  instead of reloading the page.

## 2026-12-12 — Events calendar (high-impact scheduled events)

- **Rule added to CLAUDE.md:** never drop high-impact events from US, CA, UK,
  EZ, CH, JP, AU, NZ or CN.
- **Two inputs.** `config/events.yaml` holds dates typed in by hand from
  official calendars, each with its source URL. `data/events_auto.yaml`
  (git-ignored) is rebuilt at startup and daily from machine-readable official
  calendars: BEA ICS (PCE, GDP advance), Eurostat euro-indicators ICS (flash
  and final HICP, PPI, flash GDP) and TreasuryDirect JSON (10Y/30Y auctions).
  A hand entry wins over an auto one for the same economy, type and day. A
  failing source is reported; the previous file is kept.
- **Date-only events.** When a calendar gives a date but no time, the event is
  listed as "time not confirmed" and is not a countdown target. No time is
  guessed.
- **Tagging.** Each economy has default instruments (e.g. CA → USD/CAD, CA10Y;
  UK → GBP/USD, UK100, gilts; JP → USD/JPY, Nikkei, JGB). The loader rejects
  unknown instrument ids.
- **Display.** Countdown to the next timed event in the top bar; "This week"
  list (today + 7 days) above the feed; Zurich time; every event links to its
  source. Not filtered by focus/context tier.
- **Auto-fill keeps old data on failure.** Each fetched event records its
  feed; if a feed fails or suddenly returns nothing, its previous events are
  kept (and the report says so). Bad fetched rows are skipped and logged; they
  never hide the hand-checked events. Responses over 5 MB are refused.
- **Treasury reopenings** ("9-Year 10-Month", "29-Year 11-Month"...) count as
  10Y and 30Y auctions. A 10Y and a 30Y auction on one day are both kept.
- **Coverage test uses today's date** (next 14 days), as requested: it goes red
  when the calendar hasn't been filled for the coming month. That's the point:
  add the next month's official dates when it fails.
- **Meeting days.** BoJ and RBA pages give meeting dates, not announcement
  times; the event is placed on the meeting's final day.

### Not in events.yaml: could not be verified automatically (2026-12-12)

Fill these in by hand from the URL, then move them into `config/events.yaml`.

| What | Why missing | Where to check |
|---|---|---|
| Swiss CPI (FSO) dates | FSO pages redirect to a language-choice page for scripts | https://www.bfs.admin.ch (Statistics → Prices → Consumer price index) |
| Swiss GDP (SECO) | not fetched | https://www.seco.admin.ch (Economic situation → GDP quarterly estimates) |
| New Zealand CPI and GDP (Stats NZ) | release calendar is loaded by script | https://www.stats.govt.nz/release-calendar/ |
| RBNZ Monetary Policy Statement / OCR dates | 403 to our User-Agent | https://www.rbnz.govt.nz/monetary-policy/monetary-policy-decisions |
| PBoC loan prime rate (monthly) | pbc.gov.cn 403; chinamoney page doesn't state the day | https://www.chinamoney.com.cn/english/bmklpr/ |
| China GDP (Q4) | NBS 2026 calendar ends December; 2027 calendar not yet published | https://www.stats.gov.cn/english/PressRelease/ReleaseCalendar/ |
| Japan GDP (Cabinet Office), Corporate Goods Price Index (BoJ) | no schedule on the page / schedule is an XLSX not yet parsed | https://www.esri.cao.go.jp/en/sna/sokuhou/sokuhou_top.html, https://www.boj.or.jp/en/statistics/outline/index.htm |
| Japan CPI time of day | page gives dates only | https://www.stat.go.jp/english/data/cpi/1582.html |
| Germany CPI and GDP (Destatis), France CPI and GDP (INSEE) | Destatis calendar 404 at the tried URLs; INSEE calendar loaded by script | https://www.destatis.de/EN/Home/_node.html, https://www.insee.fr/en/information/2107811 |
| Ifo business climate, ZEW sentiment | ifo serves a JavaScript challenge; ZEW page 404 | https://www.ifo.de/en, https://www.zew.de/en |
| Flash PMIs (US, EZ, UK, JP, AU) — S&P Global | 403 | https://www.pmi.spglobal.com/Public/Release/ReleaseDates |
| ISM manufacturing and services | calendar redirects to a login | https://www.ismworld.org/supply-management-news-and-reports/reports/rob-report-calendar/ |
| ECB, BoE, FOMC, BoJ, SNB, RBA decision times | calendars give dates only, so these are never the countdown target | links in `config/events.yaml` |
| FOMC minutes (Dec meeting) | the Fed says "three weeks after"; exact date not on the calendar page yet | https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm |
| Canada Labour Force Survey (December, early January) | StatCan calendar page read showed no LFS in the window; January not yet checked | https://www150.statcan.gc.ca/n1/dai-quo/cal2-eng.htm |
| January 2027 dates for CA, UK, CH, JP, AU, NZ, CN (CPI etc.) | not yet entered; the coverage test will flag them from about 18 December | each official calendar above |
| China activity data (retail sales, industrial production), BoJ Tankan | not in the requested list; not added | https://www.stats.gov.cn/english/PressRelease/ReleaseCalendar/ |
| Australia CPI | none in the ABS December calendar; January not checked | https://www.abs.gov.au/release-calendar/future-releases |
| US retail sales (January 2027 onwards) | Census 2027 calendar not read | https://www.census.gov/economic-indicators/calendar-listview.html |
| Bank of Canada, RBA, RBNZ main sites | BoC and RBA pages loaded through a web reader; our direct requests got 403 | as above |

BLS pages (CPI, PPI, NFP) block our direct requests (403). The December 2026
and January 2027 BLS schedules were read through a web reader and typed in by
hand. BLS asks automated clients to send contact details in the User-Agent;
we don't send personal data, so BLS stays manual.

## 2026-12-13 — Step 3: scoring and price reaction

- **Score** = 0.20·source + 0.35·topic + 0.10·novelty + 0.15·velocity +
  0.20·reaction (`config/scoring.yaml`). Signal at 60, alert at 80 (step 4).
  The result: an **official** release on a high topic (rate decision, CPI) is a
  signal on its own (65); a single **major-outlet** headline on a high topic
  scores 59 and needs a second outlet within 15 min or a real price move to
  pass. A rumour or opinion piece can't reach 60.
- **Topics** are ordered regex lists, first match wins; "low" (previews,
  opinion, central-bank admin and research) is checked first. Central banks
  are split: *policy* (decisions, rates, minutes of FOMC/MPC, named speakers
  with a quote) = high; a bare mention of the bank = medium. Without that, Fed
  enforcement actions, SNB Bank Council nominations, BoJ research papers and
  BoE committee minutes all passed (seen on real data).
- **Novelty**: a new story close (cosine ≥ 0.50) to a recent story *already in
  the signal feed* that it did not merge with (a rehash) scores lower; nothing
  similar shown = 1. Previews don't count, and a different figure (forecast vs
  release) is new information. Stories from before step 3 start at 1.
- **Price reaction**: |move| from the minute before first seen to +5 and +30
  min, divided by the median move over the same length in the last 5 days of
  1-minute bars; 3× the usual = full marks. First ticker of each focus/context
  instrument; linked baskets are not used. Checked once a minute, only for
  stories that could still reach 60 (saves requests). Closed market: nothing
  stored, nothing guessed.
- **Prices from Yahoo's chart endpoint directly** (the endpoint yfinance
  wraps), with httpx, which we already use: no new dependency, our honest
  User-Agent, size and ticker checks. ^V2TX removed (404).
- **Calibration** (2026-12-13, real data, 1.5 days of live polling plus feed
  back-catalogue): admin/research noise fixed as above. On the live days there
  were 0 signals on Saturday 12 Dec (no official releases, markets shut) and
  the FOMC statement, BoC hike and SNB assessment on 9–10 Dec. **The "5–15
  signals on a normal day" target is not yet verified**: it needs a weekday
  with markets open (price reactions only happen then). Check the count on the
  first weekday and adjust the threshold or weights.
- **Review fixes (2026-12-13)**: rule 6 — the reviewer found real releases
  ("Consumer Price Index", "Employment Situation", "OCR increased", "Bank
  Rate maintained", BEA "Personal Income and Outlays") matching no topic, and
  broad low words ("conference", "appoint", "live updates", "research")
  that could hide policy news. Added release/decision patterns, narrowed low
  ones, and a regression test list of release titles that must stay high.
  "minutes" and "budget" only count in policy context. A window's end price
  is taken only once the data reaches it (delayed feeds); a failing ticker
  waits 15 min; partial price failures show in the footer; the median
  computation runs off the event loop. "delayed" is shown next to moves.
- **Feedback**: one verdict per story (useful / noise, click again to clear),
  `POST /api/feedback`, JSON only with an Origin / Sec-Fetch-Site check so
  another web page can't click for you. Weekly summary at `/summary`.
- **Re-scoring**: a story is re-scored when it gains a headline or a price
  reaction, and the last 7 days at start so `scoring.yaml` edits apply.
  The signal feed covers 24 h; older signal stories move to "All headlines".
  A row moves between "All headlines" and the signal feed live; it is never
  announced as new.

## 2026-12-13 — Step 4: "why it matters" line and phone alerts

**Status: strict mode built, not committed.** Alerts and the line work end to
end (Telegram test message sent OK). 1572 tests pass, 99 % line and branch
coverage. Testing and review agents done; model evaluation below.

### Decision: strict mode for directions (agreed 2026-12-13)

Goal: a wrong up/down direction must be virtually impossible. A language
model can always be confidently wrong (two independent answers agreed on
"RBA raises rate → audusd down"), and markets react to the *surprise*, not
the event (an expected hike with soft guidance can weaken the currency). So:

1. **Code decides directions, never the model.** A small reviewed rule table
   maps (event type, economy, surprise) to directions, e.g. CPI above
   forecast → that country's yields up, currency up, stocks down; unexpected
   cut → currency down, yields down; explicit supply loss → oil up. Every
   rule has tests.
2. **A direction needs a surprise stated in the headline**: actual vs
   forecast numbers parsed by code, or explicit words ("above/below
   forecast", "unexpectedly", "more than expected"). No stated surprise → no
   direction ("RBA raises cash rate" alone gets none).
3. **The model only fills a fixed form** (event, economy, surprise), each
   field backed by words in the headline, asked twice and must agree; it also
   writes the short channel text, which may not state a direction the rules
   don't back (existing `direction.unsupported` check). Anything unchecked →
   no direction.
4. **Market check**: when the +5 min price reaction (step 3) is in, a
   direction the market contradicted by more than the usual move is removed
   from the page and marked "market disagreed".
5. **Test set** grows to ~150 cases incl. tricky ones ("hike as expected",
   "beat but weak guidance"); a model or prompt is used only with 0 wrong.
6. **Alerts (option a)**: include directions, labelled "textbook reaction",
   only when the surprise came from code-parsed numbers or an explicit word
   like "unexpectedly"; otherwise the alert has no directions and the page
   shows them after the market check.
7. **Model**: likely qwen2.5:3b (faster) once it only fills the form; the
   test set decides.

Expect far fewer stories with directions (data releases with a stated
surprise, unexpected rate moves, explicit supply shocks); others get the
channel text only, or no line.

### Built

- **Line**: local Ollama only (`config/assistant.yaml`; non-local URL, query,
  path or a proxy are refused/ignored). One background worker, one story at a
  time; alert-level stories go first in the queue.
- **Strict mode** (`meridian/surprise.py`): code reads (event, economy,
  surprise) from every headline of the story; a fixed rule table gives the
  textbook first reaction for tagged instruments (currency, that economy's
  yields; stocks only for inflation and rate surprises; oil for inventories
  and OPEC output). The model fills the same form twice in different words;
  directions show only when both match the code, and the line is then
  written by code ("US inflation above expectations → us10y up."). Otherwise
  the line is the model's channel text, rejected if it states any direction.
  No direction for: no stated surprise, in line, speculation or comment
  (modal words, "?", speaker labels, negation, old or upcoming data), several
  economies, events or figures, an event not in the table (PPI, sentiment,
  earnings, supply shocks), China (no tracked currency), or a headline that
  itself reports the opposite move. Final line: ≤ 20 words, ≤ 160 chars, no
  number or link not in the headlines; shown as "interpretation:".
- **Market check**: directions stored apart (`stories.why_moves`); one the
  market moved against by more than its usual move (any window) is removed
  from the page and marked "market disagreed". Lines from before strict mode
  are cleared once and written again.
- **Alerts** label directions "textbook reaction" (they go out before the
  market check).
- **Test set**: `tests/why_cases.py`, 183 cases (code exact on all), plus
  agent-written trap tests (`test_step4_strict_edges.py`, `test_review_step4.py`).
- **Ollama down**: shown without the line, footer says why, retried after 2
  min; a sweep every 5 min (also on busy days) re-queues missing lines and
  fresh unsent alerts.
- **Alerts**: Telegram, plain text, previews off; score ≥ 80, a **focus** tag
  (brief §3), ≤ 60 min old, outside quiet hours 23:00–07:00 Zurich; at most
  once per story (atomic claim); quiet/stale final; a connection error (not
  delivered) is retried, any other failure is final (never risk a double).
- **Secrets**: token and chat ID only from `.env`, format-checked, never in a
  repr, error, log, footer or the database; test chat IDs have < 5 digits so
  gitleaks' chat-ID rule stays meaningful.
- **Tests** never call a model or Telegram (conftest blocks both).
- **Review fixes (2026-12-13)**: no direction when an unsigned number follows
  a fall word a few words back ("GDP contraction of 0.5% vs 0.2%"), when a
  second unlabelled figure is present ("core 3.6% vs 3.5%"), when the
  surprise belongs to something else ("dissent higher than expected"), or
  when a contrast clause gives another result ("but headline lower"). More
  market names and past tenses count as a stated opposite move ("S&P 500
  rallies", "dollar fell", "gilts", "cable"). Every headline of a story (not
  only the first three) can block a direction. Telegram errors also hide the
  chat ID; any unexpected error names its type only.

### Model choice (2026-12-13)

Evaluation on the final code, 183 cases, 188 expected directions, real local
model on CPU:

| Model | Wrong | Right | Not shown | Time per story |
|---|---|---|---|---|
| qwen2.5:3b | 0 | 83 | 105 | ~8 s |
| qwen2.5:7b | 0 | 147 | 41 | ~30 s |

Chosen: **qwen2.5:7b** (same 0 wrong, far more directions; an alert may
arrive about half a minute later). Set in `config/assistant.yaml`.

### Next

Committed as 73b5f84; then step 5.

## 2026-12-13 — Step 5: top bar, markets panel, spreads, new look

- **Look**: inspired by the layout of a private reference design (not in the
  repo), with MERIDIAN's own colours: graphite panels,
  high-contrast text, one amber accent; green and red only for price moves.
  No external fonts, images or scripts; CSP unchanged (no inline code).
- **Quotes** come from Yahoo's batch "spark" endpoint (20 symbols per call,
  every 2 minutes) instead of one call per ticker: 5 calls cover all 88
  tickers. No new dependency. Kept in memory only; a failed refresh keeps the
  last values and shows in the status list.
- **Yields without a free intraday ticker** use official end-of-day data
  (US Treasury, Bank of Canada, Bundesbank, Bank of England, Japan MoF),
  fetched every 6 hours. France and Italy: ECB monthly averages only (Banque
  de France needs a key, Banca d'Italia has no simple daily series), so
  OAT–Bund and BTP–Bund are monthly and labelled so.
- **Unavailable**: Swiss 10Y (SNB portal stale since 2025), Australian and New
  Zealand 10Y (RBA/RBNZ answer 403 to automated readers). Shown as
  unavailable with the reason; we don't pretend with a browser User-Agent.
- **Spreads** only on dates both legs share (US 2s10s, US–Bund, US–JGB,
  OAT–Bund, BTP–Bund); never mixing a live Yahoo leg with an official leg.
- **Sparklines** are drawn on the server as SVG point lists; the page script
  accepts only digits, commas, dots and spaces for them.

### Next

This was the last build step in the brief (section 10). Next: tune the look
and the scoring from daily use and feedback.

## 2026-12-13 — After step 5: yields, story updates, RBNZ

- **Swiss, Australian and NZ 10Y** (asked: can't we get them?): no free,
  current, keyless daily source exists (SNB portal stale since 2025; RBA and
  RBNZ answer 403 to automated readers; no Yahoo tickers). The OECD publishes
  all three as monthly averages (free, CC BY 4.0, keyless), so they are now
  shown, labelled monthly, like France and Italy from the ECB. We don't fake a
  browser to get past the RBA/RBNZ blocks.
- **A story moves back to the top when a joining headline adds news**
  (decided by the user): a new figure (years aside; numbers that are part of
  a name, tenor or date such as "G7", "Q3", "10-year", "10Y", "S&P 500",
  "Dec 17" don't count), or at least 2 new rare
  words in a sentence less similar than 0.80 to every earlier headline of the
  story (`config/matching.yaml`). Calibrated on the 77 joined headlines
  stored so far: developments ("Seven killed…", "Senate passes funding bill",
  "Russia ready to offer aid") move up; rewordings and the 15 near-identical
  CFTC lines don't. The row shows the update time, marked "updated", with the
  first-seen time on hover; the 24 h signal window follows the update time.
  Alerts are unchanged: at most one per story, only while it is fresh.
  Testing fixes: the same figure written differently ("3%" / "3 percent",
  "1,700" / "1700", "2.90%" / "2.9%") is not new; an earlier headline that
  arrives late and becomes the lead is not an update; the check compares with
  every stored headline of the story, not only those still in memory.
- **RBNZ** (decided by the user): not noise when it gives guidance on rates,
  yields, inflation or CPI. Decisions, the MPS and Governor/MPC speeches on
  inflation or policy stay high. Research papers and process items that only
  mention monetary policy (schedule dates, review changes, MPC appointments,
  "How well…?" analytical notes) are now low. Research patterns are anchored
  to the start of the title so "Lagarde: monetary policy affects inflation…"
  stays high. Any headline starting with "How" and ending with "?" is low,
  like the existing "Why…" rule (previews and explainers). On all stored headlines this
  changes 14 RBNZ items and nothing from other sources. Old stories keep
  their old score until re-scored (stories from the last 7 days are re-scored
  at start).

## Open questions

- Story updates: a figure stated in words in one headline and in digits in
  another ("quarter point" / "25 bp", "seven" / "7") counts as a new figure
  and moves the story up. Rare; left as is unless it shows up in daily use.

- CNBC has no dedicated "Markets" RSS id verified yet; using Top News, Economy,
  Finance and Investing.
- BoJ feed is broad (all announcements); admin and research items are kept
  low. Mark items "noise" if unwanted, then we adjust.
- After an SSE reconnect, rows whose score changed only through a price
  reaction are not replayed; a page reload shows them.
