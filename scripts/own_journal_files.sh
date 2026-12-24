#!/usr/bin/env bash
# own_journal_files.sh DEST [BASE]: copy to DEST the journal files that this job wrote or changed.
#
# Stored files may count toward the account's 500 MB; the whole journal is 14 MB zipped and grows.
# BASE is the published commit to compare with (default: where this checkout left origin/main).
# If the comparison itself fails, everything is copied: too much beats a lost record.
set -euo pipefail
mkdir -p "$1"
dest=$(cd "$1" && pwd)
cd "$(dirname "$0")/../bot/journal"
list=$(mktemp)
if base=${2:-$(git merge-base HEAD origin/main)} &&
   git diff --name-only --relative --no-renames --diff-filter=d -z "$base" -- . > "$list" &&
   git ls-files --others -z . >> "$list"; then
  xargs -0r cp --parents -t "$dest" < "$list"
else
  cp -R . "$dest/"
fi
