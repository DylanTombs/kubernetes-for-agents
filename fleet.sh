#!/usr/bin/env bash
# Real agents on your laptop. Needs Docker running, kind, kubectl and ANTHROPIC_API_KEY.
#   ./fleet.sh up              start the cluster, build the image, add every agent in agents.toml
#   ./fleet.sh apply           after editing agents.toml
#   ./fleet.sh now <agent>     run one straight away
#   ./fleet.sh logs <agent>    what its last go said
#   ./fleet.sh pause           stop anything new starting
#   ./fleet.sh down            delete the cluster
set -euo pipefail
cd "$(dirname "$0")"
NAME=agents
K=(kubectl --context "kind-$NAME")
need() { command -v "$1" >/dev/null || { echo "error: $1 isn't installed" >&2; exit 1; }; }

apply() { python3 fleet.py render | "${K[@]}" apply --prune -l fleet=agents --prune-allowlist=batch/v1/CronJob -f -; }

case "${1:-}" in
  up)
    need docker; need kind; need kubectl
    : "${ANTHROPIC_API_KEY:?set ANTHROPIC_API_KEY first}"
    python3 fleet.py names >/dev/null
    kind get clusters 2>/dev/null | grep -qx "$NAME" || kind create cluster --name "$NAME"
    docker build -q -t agent:local image
    kind load docker-image agent:local --name "$NAME"
    printf 'ANTHROPIC_API_KEY=%s\n' "$ANTHROPIC_API_KEY" \
      | "${K[@]}" create secret generic agent-key --from-env-file=/dev/stdin --dry-run=client -o yaml | "${K[@]}" apply -f -
    apply ;;
  apply) apply ;;
  now) "${K[@]}" create job --from="cronjob/${2:?which agent?}" "$2-$(date +%s)" ;;
  logs)
    pod=$("${K[@]}" get pods --sort-by=.metadata.creationTimestamp -o name | grep "^pod/${2:?which agent?}-" | tail -1) || { echo "no goes yet" >&2; exit 1; }
    "${K[@]}" logs "$pod" ;;
  pause) for a in $(python3 fleet.py names); do "${K[@]}" patch cronjob "$a" -p '{"spec":{"suspend":true}}'; done ;;
  down) kind delete cluster --name "$NAME" ;;
  *) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
