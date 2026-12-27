#!/usr/bin/env bash
# Source in the publish step only, after scanning and committing. No secret in
# argv, .git/config, origin, workflow outputs or a subsequent step's environment.
set +x
: "${GITHUB_REPOSITORY:?missing repository}" "${PUSH_TOKEN:?missing publish token}"
remote="https://github.com/${GITHUB_REPOSITORY}.git"
git remote set-url origin "$remote" || return 1
auth=$(printf 'x-access-token:%s' "$PUSH_TOKEN" | base64 -w0) || return 1
printf '::add-mask::%s\n' "$auth"
export GIT_CONFIG_COUNT=1
export GIT_CONFIG_KEY_0="http.${remote}.extraheader"
export GIT_CONFIG_VALUE_0="AUTHORIZATION: basic ${auth}"
unset auth PUSH_TOKEN
