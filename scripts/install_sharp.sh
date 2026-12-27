#!/usr/bin/env bash
# Install only the public page reader used by Sharp Search. Run before the job has keys.
# The module never runs here. It lives with the research Python, outside the bot's imports.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
venv="${RUNNER_TOOL_CACHE:?}/forecast-research"
# Belluxx/sharp-search 0bd65502f6e06bb12c970aaa6b9a1a4e610f26a0, src/fetch.py
digest=eab6ddf39742b600f530f42486365e19855f29d4625da2695eb84e066191bee1
"$venv/bin/pip" install --quiet --only-binary=:all: --require-hashes -r "$root/bot/reader-requirements.txt"
source_file="$root/bot/vendor/sharp-search/fetch.py.txt"
echo "$digest  $source_file" | sha256sum --check --status
install -m 0444 "$source_file" "$venv/sharp_fetch.py"
