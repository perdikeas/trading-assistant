#!/usr/bin/env bash
# Pre-push security checks (MERIDIAN_BRIEF.md, section 2b).
# Run before every push. Exits non-zero if anything needs attention.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)"

fail=0
say()  { printf '\n== %s\n' "$*"; }
bad()  { printf 'FAIL: %s\n' "$*"; fail=1; }
good() { printf 'ok: %s\n' "$*"; }

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

say "git status"
git status --short

say "commits not yet on the remote"
upstream=$(git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null || true)
if [ -n "$upstream" ]; then git log --oneline "$upstream..HEAD"; else git log --oneline -n 10; fi

say "gitleaks (default rules + .gitleaks.toml)"
cfg=(--config .gitleaks.toml)
if ! command -v gitleaks >/dev/null; then
  bad "gitleaks not installed"
else
  gitleaks git --redact --no-banner --log-level warn "${cfg[@]}" && good "history clean" || bad "gitleaks found something in history"
  gitleaks git --staged --redact --no-banner --log-level warn "${cfg[@]}" && good "staged changes clean" || bad "gitleaks found something staged"
  # Copy exactly the files git would publish (tracked + untracked, not ignored)
  # and scan that copy. Ignored files such as .env are never read.
  mkdir -p "$tmp/tree"
  # -P: copy symlinks as links, never what they point to (could be .env).
  if ! git ls-files -co --exclude-standard -z | xargs -0 -r cp -P --parents -t "$tmp/tree" --; then
    bad "could not copy every publishable file for scanning (deleted but not staged?)"
  fi
  gitleaks dir "$tmp/tree" --redact --no-banner --log-level warn "${cfg[@]}" && good "publishable files clean" || bad "gitleaks found something in the files to publish"
fi

say "ignored files"
for p in .env data/meridian.db data/meridian.log; do
  git check-ignore -q "$p" && good "$p ignored" || bad "$p is NOT ignored"
done
tracked=$(git ls-files | grep -E '(^|/)\.env($|\.)|\.(db|sqlite3?|log)$|^data/' | grep -v '\.env\.example$' || true)
[ -z "$tracked" ] && good "no secret/data files tracked" || bad "tracked files that must not be: $tracked"

say "personal data and key-like strings (files to publish + full history)"
email=$(git config user.email || true)
# Any home path (not just yours), excluding the two security scripts that contain the pattern itself.
paths="(/home/|/Users/|[Cc]:(\\\\)+Users(\\\\)+)[A-Za-z0-9._-]+"
keys="(api[_-]?key|token|secret|password)[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9_\-]{16,}|chat[_-]?id[\"']?\s*[:=]\s*[\"']?-?[0-9]{5,}"
# grep_* MODE PATTERN: MODE is -E (regex), -iE (case-insensitive) or -F (literal)
grep_tree() { grep -rnI "$1" -- "$2" "$tmp/tree" --exclude=prepush_check.sh --exclude=pre-commit 2>/dev/null | sed "s|$tmp/tree/||" || true; }
grep_hist() { git log -p --all --format= -- . ':!scripts/prepush_check.sh' ':!.githooks/pre-commit' | grep -n "$1" -- "$2" || true; }
# Drop a hit only if the matched value itself is an obvious placeholder.
real_keys() { while IFS= read -r line; do
  printf '%s\n' "$line" | grep -oiE "$keys" | grep -qviE 'dummy|SECRETVALUE|example|xxxx' && printf '%s\n' "$line"
done; true; }
for where in tree hist; do
  label=$([ $where = tree ] && echo "files to publish" || echo "history")
  hits=$(grep_$where -E "$paths")
  [ -z "$hits" ] && good "$label: no local home paths" || bad "$label: local paths found:"$'\n'"$hits"
  if [ -n "$email" ]; then
    hits=$(grep_$where -F "$email")
    [ -z "$hits" ] && good "$label: your email is not in any file content" || bad "$label: your email appears:"$'\n'"$hits"
  fi
  hits=$(grep_$where -iE "$keys" | real_keys)
  [ -z "$hits" ] && good "$label: no hard-coded keys or chat IDs" || bad "$label: possible keys:"$'\n'"$hits"
done

say "GitHub secret scanning and push protection"
if ! command -v gh >/dev/null; then
  bad "gh not installed; check Settings -> Advanced Security manually"
elif ! remote=$(gh repo view --json nameWithOwner -q .nameWithOwner 2>/dev/null) || [ -z "$remote" ]; then
  bad "could not identify the GitHub repo with gh"
elif ! info=$(gh api "repos/$remote" --jq '[.visibility, (.security_and_analysis.secret_scanning.status // "unavailable"), (.security_and_analysis.secret_scanning_push_protection.status // "unavailable")] | @tsv' 2>/dev/null) || [ -z "$info" ]; then
  bad "GitHub API call failed; cannot confirm protection"
else
  IFS=$'\t' read -r vis ss pp <<<"$info"
  echo "visibility=$vis secret_scanning=$ss push_protection=$pp"
  if [ "$ss" = enabled ] && [ "$pp" = enabled ]; then
    good "GitHub protection on"
  elif [ "$vis" = public ]; then
    bad "repo is public but secret scanning / push protection is off: Settings -> Advanced Security"
  else
    echo "note: unavailable while the repo is private; turn both on right after making it public"
  fi
fi

say "result"
if [ $fail -eq 0 ]; then echo "ALL CHECKS PASSED"; else echo "CHECKS FAILED"; fi
exit $fail
