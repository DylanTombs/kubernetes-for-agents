#!/bin/sh
# One go of one agent: get the code, do the task, print the answer. The pod is thrown away after.
set -eu
: "${TASK:?no task given}"
if [ -n "${REPO:-}" ]; then git clone --quiet --depth 20 "$REPO" code; cd code; fi
exec claude -p "$TASK" --model "${MODEL:-sonnet}" --max-budget-usd "${MAX_DOLLARS:-0.50}" \
  --allowedTools "Read,Grep,Glob,Bash" --no-session-persistence
