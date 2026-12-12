# MERIDIAN — instructions for Claude Code

MERIDIAN is a free, local, news-first market assistant for one trader. The full specification is `MERIDIAN_BRIEF.md`. Read it before starting any build step, and re-read the relevant section when you're unsure.

## Non-negotiable (overrides everything else)

1. **Public repo, zero secrets.** This repository is public on GitHub. Never commit API keys, tokens, chat IDs, passwords, personal data (names, addresses, local paths with a username), the database, logs or fetched headlines. Keys live only in `.env`, which is git-ignored.
2. **Zero cost.** Everything is free: free feeds, the free Finnhub plan, yfinance, a local Ollama model, a free Telegram bot. No paid APIs, credits, trials that need a card, or cloud services. If something seems to need money, stop and propose a free alternative.
3. **Paranoid by default.** Assume a hostile stranger reads every file and every commit in the history. When unsure whether something is safe, treat it as unsafe, stop and ask.
4. **I push, you don't.** Never run `git push`. Never use `git add .`, `git add -A` or `--no-verify`. Add files by name.
5. **Home network only.** Never expose the app to the internet: no port forwarding, tunnels or public hosting.
6. **Never drop high-impact events from any major economy** (US, Canada, UK, Eurozone, Switzerland, Japan, Australia, New Zealand, China). Canadian events are reported like all others.

## How we work

- One build step at a time (`MERIDIAN_BRIEF.md`, section 10).
- Start each step with a five-line plan. End it by running the app and the tests.
- Before any push, run `scripts/prepush_check.sh` (brief, section 2b) and show me the results. It covers:
  - review `git status` and the staged diff;
  - run `gitleaks` on staged changes and on the full history;
  - run `git check-ignore -v .env`;
  - search the code for key-like strings and personal data.
- After each step, stop and report:
  - how to run it;
  - what works;
  - what failed;
  - the check results;
  - the next step.

  Wait for my feedback before continuing.
- Never invent data. If a source fails, show it as unavailable and log the reason.
- Keep it simple. Add a dependency only when it clearly saves work, and note it in `DECISIONS.md`.
- Store times in UTC; display them in Europe/Zurich.

## Development workflow (agents)

- **TDD where it fits** (pure logic: dedup, tagging, scoring, time, parsing):
  write the failing test first, then the code. Aim for high coverage
  (target ≥ 95 % line coverage on `meridian/`, branch coverage reported, measured with pytest-cov).
- **Testing agent after coding:** when a step's code is written, a separate
  testing agent reviews the tests, adds missing edge cases and failure-path
  tests, and reports coverage. Skip it for trivial changes (docs, config).
- **Reviewing agent before a significant push** (end of each build step):
  a fresh agent reviews the whole diff for security (secrets, personal data,
  XSS, network exposure, log leaks), correctness and brief compliance.
  Fix what it finds, then run `scripts/prepush_check.sh`.
- **Repeats are never "new":** a headline that carries the same news as one
  already stored (any outlet, any wording) must not appear as a new item or
  trigger an alert; it joins the existing story. Exact-duplicate checks are
  only the first layer.

## Files to keep up to date

- `README.md`: setup, getting the free keys, running, what to do if a key leaks.
- `DATA_SOURCES.md`: each source with its URL, terms, polling interval and status.
- `DECISIONS.md`: short dated log of choices and open questions.

## Commands

- Install: `python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt`
- Enable hook: `git config core.hooksPath .githooks`
- Run: `.venv/bin/python -m meridian` → http://localhost:8000
- Test: `.venv/bin/python -m pytest -q`
- Coverage: `.venv/bin/python -m pytest -q --cov=meridian --cov-branch --cov-report=term-missing`
- Pre-push checks: `scripts/prepush_check.sh`
- gitleaks: `gitleaks git --staged --redact` (staged), `gitleaks git --redact` (history)
