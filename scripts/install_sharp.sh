#!/usr/bin/env bash
# Install only the public page reader used by Sharp Search. Run before the job has keys.
# The module never runs here. It lives with the research Python, outside the bot's imports.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
venv="${RUNNER_TOOL_CACHE:?}/forecast-research"
rev=0bd65502f6e06bb12c970aaa6b9a1a4e610f26a0
digest=eab6ddf39742b600f530f42486365e19855f29d4625da2695eb84e066191bee1
"$venv/bin/pip" install --quiet --only-binary=:all: --require-hashes -r "$root/bot/reader-requirements.txt"
tmp=$(mktemp)
trap 'rm -f -- "$tmp"' EXIT
curl -fsS --max-time 20 "https://raw.githubusercontent.com/Belluxx/sharp-search/$rev/src/fetch.py" -o "$tmp"
echo "$digest  $tmp" | sha256sum --check --status
install -m 0444 "$tmp" "$venv/sharp_fetch.py"
