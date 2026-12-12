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

## Open questions

- CNBC has no dedicated "Markets" RSS id verified yet; using Top News, Economy,
  Finance and Investing.
- RBNZ and BoJ feeds are broad (all announcements). Scoring in step 3 should
  keep them quiet unless they're policy-related.
