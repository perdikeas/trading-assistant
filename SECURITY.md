# Security

MERIDIAN is a local, single-user app. This repository is public and must never
contain secrets or personal data.

## Repository protection (owner checklist)

- [ ] **Secret scanning** on: Settings → Advanced Security → Secret Protection.
- [ ] **Push protection** on: same page. It blocks pushes that contain keys.
- [ ] Personal account: Settings → Code security → *Push protection for yourself*.

Both repository features are free for **public** repositories. While the repo is
private on a personal account they are unavailable, so turn them on **right
after making it public**. `scripts/prepush_check.sh` reports their status and
fails if the repo is public and either is off.

## Local safeguards

- `.env` holds all keys and is git-ignored; `.env.example` has empty values.
- `.githooks/pre-commit` runs gitleaks on every commit and blocks `.env`,
  database, log and `data/` files. Enable with `git config core.hooksPath .githooks`.
- `scripts/prepush_check.sh` runs before every push: gitleaks on staged changes,
  history and working tree; ignore rules; personal-data and key searches; GitHub
  protection status.
- Never `git add .` / `git add -A` / `--no-verify`.

## If a secret leaks

See README.md → "If a secret leaks". Revoke the key first; deleting the commit
is not enough.

## Reporting

This is a personal project. If you spot a problem, open an issue without
including any secret values.
