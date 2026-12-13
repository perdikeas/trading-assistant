# MERIDIAN

A free, local, news-first market assistant. It polls free news feeds and
central-bank press releases and shows the headlines on one page, updated live.
It runs on your own computer and costs nothing.

> **Status:** build step 1 (raw feed). Deduplication into stories, tagging,
> scoring, prices and alerts come in later steps.

## Safety first

- **Home network only.** MERIDIAN has no login. Never expose it to the
  internet: no port forwarding, no tunnels (ngrok, Cloudflare Tunnel, …), no
  public hosting. By default it listens on `127.0.0.1` (this computer only).
- **Secrets live only in `.env`**, which git ignores. Never put a key anywhere
  else.
- Your database, logs and fetched headlines stay in `data/`, which git ignores.
  Headlines are publishers' content: keep them local and don't republish them.

## Setup

Requirements: Python 3.12, git, [gitleaks](https://github.com/gitleaks/gitleaks).

```bash
python3.12 -m venv .venv
# CPU-only PyTorch first (much smaller than the default build)
.venv/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu
.venv/bin/pip install -r requirements.txt
cp .env.example .env              # then fill in the values you have
git config core.hooksPath .githooks   # enables the gitleaks pre-commit hook
```

**gitleaks** (required for committing, since the pre-commit hook blocks commits
without it): download the `linux_x64` archive and `checksums.txt` for the latest
version from the gitleaks GitHub releases page, check them with
`sha256sum -c`, and put the `gitleaks` binary on your `PATH` (e.g.
`~/.local/bin`). On Ubuntu, `sudo apt install gitleaks` also works.

### Free keys (all optional; missing ones show as "unavailable")

| Variable | Where to get it |
|---|---|
| `FINNHUB_API_KEY` | Sign up for the free plan at finnhub.io (no card), then copy the key from the dashboard. |
| `TELEGRAM_BOT_TOKEN` | Optional. See "Phone alerts" below. |
| `TELEGRAM_CHAT_ID` | Optional. See "Phone alerts" below. |

Optional settings in `.env`:

| Variable | Default | Meaning |
|---|---|---|
| `MERIDIAN_HOST` | `127.0.0.1` | To open it from your phone on the home Wi-Fi, set this to this computer's **home LAN address** (e.g. `192.168.1.20`). Avoid `0.0.0.0`: it listens on every network the laptop joins, including public Wi-Fi, and the app has no login. |
| `MERIDIAN_PORT` | `8000` | |
| `MERIDIAN_ALLOWED_HOSTS` | *(empty)* | Extra host names the app answers to, comma-separated. `localhost`, `127.0.0.1` and `MERIDIAN_HOST` are always allowed; requests with any other `Host` header get 400 (protects against DNS rebinding). |

### "Why it matters" line (optional, free, local)

A small model on your own computer writes one line per signal story, through
[Ollama](https://ollama.com). Nothing is sent to any online AI service.

```bash
curl -fsSL https://ollama.com/install.sh | sh   # in a normal terminal (asks for sudo)
ollama pull qwen2.5:7b                          # ~4.7 GB; qwen2.5:3b (~2 GB) is faster but shows fewer directions
```

The model name is in `config/assistant.yaml`. Without Ollama, stories show
without the line and the footer says "Ollama not reachable". The line is
checked: at most 20 words, and no number that isn't in the headline; it is
labelled "interpretation" and can be wrong — never trade on it alone.

Up/down directions ("→ us10y up, eurusd down") are never chosen by the
model. They appear only when the headline itself states a surprise (actual
vs forecast, "higher than expected", "unexpectedly cuts"); fixed rules in
`meridian/surprise.py` give the textbook first reaction, and the model must
read the headline the same way twice. A direction the market then moves
clearly against is removed and marked "market disagreed". Alerts label
directions "textbook reaction" because they go out before that check.
To test a model on the case set in `tests/why_cases.py`: `.venv/bin/python scripts/eval_why.py qwen2.5:7b`.

### Phone alerts (optional, free Telegram bot)

1. In Telegram, message **@BotFather** (blue tick), send `/newbot`, pick a
   name and a hard-to-guess username ending in `bot`. Copy the token.
   Optional: `/setjoingroups` → your bot → Disable.
2. Put it in `.env` as `TELEGRAM_BOT_TOKEN=...` (no spaces around `=`).
3. Open your bot in Telegram and send it any message, then (in the project
   folder, in your own terminal; the token is read from `.env`, not printed):
   ```bash
   set -a; . ./.env; set +a; curl -s "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/getUpdates?timeout=30" | python3 -c 'import json,sys; [print((u.get("message") or {}).get("chat",{}).get("id")) for u in json.load(sys.stdin).get("result",[])]'
   ```
4. Put the printed number in `.env` as `TELEGRAM_CHAT_ID=...` and restart.

One message per story scoring 80 or more (`config/scoring.yaml`), only when a
focus instrument is tagged, never twice for the same story, never for news
older than 60 minutes, and not during quiet hours (23:00–07:00 Zurich; edit
`config/assistant.yaml`). Stories that reach 80 during quiet hours are not
sent later. The footer shows "telegram" once both values are set.

## Run

```bash
.venv/bin/python -m meridian
```

Open <http://localhost:8000>. With `MERIDIAN_HOST` set to the LAN address,
open `http://<that address>:8000` on your phone.

Edit `config/sources.yaml` to add or remove feeds (restart to apply).

On the first start MERIDIAN downloads a small sentence-embedding model
(all-MiniLM-L6-v2, about 90 MB, free) into the git-ignored `models/` folder and
files every stored headline into stories; later starts load it from disk. If
the model can't be loaded, a simpler word-matching fallback is used and the log
says so.

**Layout.** The top bar shows the Zurich clock, a countdown to the next
high-impact event and the focus instruments (last value, change today and a
small chart; each says "delayed", "closed", "eod" or "unavailable"). Below are three
columns: markets (collapsed groups: indices, commodities, FX and crypto,
yields in bp, gauges, linked stocks, and spreads), the signal feed, and this
week's events with today's counts and the source status. On a phone the
columns become tabs at the bottom (signals, markets, events). Hover a market
row to see its source and time; a dot marks freshness (amber = delayed,
grey = end of day / closed, ring = monthly, dashed = unavailable). Quotes
refresh every 2 minutes, official yields every 6 hours; see
`DATA_SOURCES.md`.

The page shows one row per story: the same news from several outlets (or
repeated by one) is a single row with a source count; click it to see every
headline. A repeat never appears as a new row. When a later headline adds
news to a story (a new figure or development, not a rewording), the story
moves back to the top, marked "updated" (hover the time to see when it first
broke). Rows are tagged with the
instruments they concern; "Focus only" hides the rest. The top bar counts down
to the next scheduled high-impact event and "This week" lists them all.

**Signal feed and scores.** Every story gets an importance score from 0 to 100
(source, topic, novelty, how many outlets carried it within 15 minutes, and
how much its tagged instruments moved 5 and 30 minutes later compared with
their usual move). Stories at or above the threshold (60) form the signal
feed; everything else is under "All headlines" (collapsed). Weights, topics
and the threshold are in `config/scoring.yaml` (restart to apply; recent
stories are re-scored at start). Price moves come from Yahoo's free, delayed
chart data and are shown next to the tags (green up, red down; yields in bp).

**Feedback.** Each row has "useful" and "noise" buttons (click again to undo).
<http://localhost:8000/summary> shows the last 7 days per source and per topic,
so you can adjust `config/scoring.yaml`.

Print next week's events: `.venv/bin/python -m meridian.events`. Scheduled
events are typed in by hand in `config/events.yaml` (with their official
source) or fetched daily from official machine-readable calendars.

## Test

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest -q --cov=meridian --cov-branch --cov-report=term-missing
```

Tests never touch the network, `.env` or `data/`.

## Before every push

```bash
scripts/prepush_check.sh
```

It runs gitleaks (staged changes, full history, and every file that would be
published), checks that `.env`, the database and logs are ignored, searches
files and history for home paths, your email, key-like strings and chat IDs,
and confirms GitHub secret scanning and push protection are on. See
`SECURITY.md` for the GitHub settings checklist.

## If a secret leaks

1. **Revoke the key immediately** in that service's dashboard (Finnhub:
   regenerate the API key; Telegram: `@BotFather` → `/revoke`). Deleting the
   commit is **not** enough: bots copy public repos within minutes, and old
   commits stay reachable.
2. Create a new key and put it only in `.env`.
3. Then clean the history (e.g. `git filter-repo`) and force-push, and check
   that nothing used the old key.
