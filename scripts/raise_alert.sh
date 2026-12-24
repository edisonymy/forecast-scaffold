#!/usr/bin/env bash
# raise_alert.sh TITLE BODY_FILE [MINUTES]: one open issue per title, a comment on it after that.
#
# With MINUTES, at most one comment in that time. Only issues and comments written by these
# workflows count: the repository is public, and a stranger's issue with the same title, or a
# stranger's comment on ours, must not be able to keep an alert quiet.
set -euo pipefail
title=$1 body=$2 minutes=${3:-0}
gh() {  # an alert must outlast a moment's trouble at GitHub
  local try
  for try in 1 2 3; do
    command gh "$@" && return 0
    [ "$try" -eq 3 ] || sleep "${ALERT_RETRY_SECONDS:-15}"
  done
  return 1
}
number=$(gh issue list --state open --search "in:title \"$title\" author:app/github-actions" \
  --json number,title --jq "[.[] | select(.title == \"$title\")][0].number // empty")
if [ -z "$number" ]; then
  gh issue create --title "$title" --body-file "$body"
  exit 0
fi
last=$(gh issue view "$number" --json createdAt,comments --jq \
  '[.createdAt, (.comments[] | select(.author.login == "github-actions") | .createdAt)] | max')
age=$(( ($(date +%s) - $(date -d "$last" +%s)) / 60 ))
if [ "$age" -lt "$minutes" ]; then
  echo "issue #$number: last alert ${age}m ago, not commenting again yet"
else
  gh issue comment "$number" --body-file "$body"
fi
