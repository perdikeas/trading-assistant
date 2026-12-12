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

## Open questions

- CNBC has no dedicated "Markets" RSS id verified yet; using Top News, Economy,
  Finance and Investing.
- RBNZ and BoJ feeds are broad (all announcements). Scoring in step 3 should
  keep them quiet unless they're policy-related.
