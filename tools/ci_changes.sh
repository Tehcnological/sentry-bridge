#!/usr/bin/env bash
# Which CI jobs a change needs (.github/workflows/ci.yml, "Detect changes"). Prints code=true|false and
# ios_ui=true|false, one per line, for $GITHUB_OUTPUT.
# Env: EVENT (pull_request, push or other), RANGE (git diff range; empty runs everything). FILES_FROM, when set,
# names a file holding the list instead of the git diff (the regression test, tests/test_ci_changes.py, uses it).
# Runs under bash -e -o pipefail, as GitHub's default shell: the file list is read from here-strings, never a pipe
# into grep -q, which exits at the first match and, with pipefail, made a long list (more than a pipe buffer) read
# as "no match" and skip every code job.
set -eo pipefail
code=true
ios_ui=true
# Anything unclear (manual run, new or rewritten history, no files) runs everything.
if [ -n "${FILES_FROM:-}" ]; then
  files=$(cat "$FILES_FROM")
elif [ -n "${RANGE:-}" ]; then
  files=$(git diff --name-only "$RANGE") || files=""
else
  files=""
fi
if [ -n "$files" ]; then
  # Docs-only changes skip the code jobs, except protected documents (verification/policy.json), whose changes the
  # Verification job's integrity step must see.
  if ! grep -qvE '^docs/|\.md$' <<< "$files" &&
     ! grep -qE '^verification/|^docs/Decoder-Spec\.md$|^\.github/|^tests/|^ios/tests/' <<< "$files"; then
    code=false
  fi
  # The ~30 min simulator UI tests run on a pull request only when the app or this workflow changes; core changes
  # still get the iOS build and adapter tests, and master runs them all.
  if [ "${EVENT:-}" = pull_request ] && ! grep -qE '^ios/|^\.github/workflows/ci\.yml$' <<< "$files"; then
    ios_ui=false
  fi
fi
[ "$code" = true ] || ios_ui=false
echo "code=$code"
echo "ios_ui=$ios_ui"
