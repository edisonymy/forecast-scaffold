#!/usr/bin/env bash
# After the credential scan, prepare the same checked journal for commit and recovery.
set -euo pipefail
git add -A bot/journal/
# Status 1 leaves protected fields for quarantine. A scanner error must stop here.
status=0
python scripts/journal_leak_guard.py --redact-model-output bot/journal/ || status=$?
if [ "$status" -gt 1 ]; then exit "$status"; fi
git add -A bot/journal/
python scripts/journal_leak_guard.py --quarantine bot/journal/
git add -A bot/journal/
python scripts/journal_leak_guard.py bot/journal/

# Export only checked files, before a failed rebase can change the working tree.
mkdir "$1"
git diff --cached --name-only --no-renames --diff-filter=d -z -- bot/journal/ |
  git checkout-index --stdin -z --prefix="$1/"
