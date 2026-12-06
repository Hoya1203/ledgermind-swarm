#!/usr/bin/env bash
# Push the project to GitHub and publish the static demo.
#
#   ./scripts/deploy_github.sh            # expects the repo to exist
#
# Requires: gh (authenticated for the account that owns the repo), git, python3.
# The GitHub App used by the assistant can write contents but cannot create
# repositories or enable Pages through the API, so this script:
#   1. pushes main (README, backend, web, docs)
#   2. pushes a gh-pages branch containing the built site at the root
#   3. tries the Pages API and reports if the setting still needs a human click
set -euo pipefail

REPO="${REPO:-Hoya1203/ledgermind-swarm}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if ! gh repo view "$REPO" >/dev/null 2>&1; then
  echo "repository $REPO does not exist yet" >&2
  exit 2
fi

echo "==> publish web/ to docs/"
python3 scripts/publish_web.py >/dev/null

echo "==> commit any pending changes"
git add -A
if ! git diff --cached --quiet; then
  git -c core.autocrlf=false commit -m "Publish demo build"
fi

echo "==> push main"
git remote remove origin 2>/dev/null || true
git remote add origin "https://github.com/$REPO.git"
git push -u origin main

echo "==> build gh-pages branch"
TMP="$(mktemp -d)"
cp -R docs/. "$TMP/"
(
  cd "$TMP"
  git init -q
  git config user.name "Hoya1203"
  git config user.email "vvbnm1203@naver.com"
  git add -A
  git -c core.autocrlf=false commit -q -m "Deploy LedgerMind Swarm demo"
  git push --force "https://github.com/$REPO.git" HEAD:gh-pages
)
rm -rf "$TMP"

echo "==> try to enable GitHub Pages"
if gh api -X POST "repos/$REPO/pages" \
     -f "source[branch]=gh-pages" -f "source[path]=/" >/dev/null 2>&1; then
  echo "Pages enabled from gh-pages"
else
  echo "Pages API refused (app lacks the pages permission)."
  echo "Pushing a gh-pages branch usually enables Pages automatically; check:"
  echo "  gh api repos/$REPO/pages --jq .html_url"
  echo "If it is still 404, open https://github.com/$REPO/settings/pages and set"
  echo "Source = Deploy from a branch, Branch = gh-pages / (root)."
fi

echo "==> verify"
sleep 5
curl -s -o /dev/null -w "site %{http_code}\n" "https://hoya1203.github.io/ledgermind-swarm/" || true
