#!/usr/bin/env bash
# The fleet from the video: real Kubernetes, simulated machines and agents. Free, no Docker, no API key.
# Needs kwok, kubectl and k9s (brew install kwok kubectl k9s).
#   ./demo.sh          start it and watch (ctrl-c to leave, then ./demo.sh down)
#   ./demo.sh down     delete it
set -euo pipefail
cd "$(dirname "$0")"
NAME=agents-demo; HERE="$PWD/.demo"
export KWOK_WORKDIR="$HERE/kwok" KUBECONFIG="$HERE/kubeconfig" K9S_CONFIG_DIR="$HERE/k9s"
for c in kwokctl kubectl k9s python3; do command -v "$c" >/dev/null || { echo "error: $c isn't installed" >&2; exit 1; }; done

launch() { # start agents in uneven bursts, as waiting for the real schedules would be slow to watch
  local bursts=(2 1 3 1 4 2 1 3) names i=0 b
  names=($(python3 fleet.py names demo/agents.toml))
  while true; do
    for b in "${bursts[@]}"; do
      for _ in $(seq 1 "$b"); do
        i=$((i + 1)); local n=${names[$((i % ${#names[@]}))]}
        kubectl create job --from="cronjob/$n" "$n-$((1000 + i * 37))" >/dev/null 2>&1 &
      done
      sleep 1; wait
    done
  done
}

case "${1:-up}" in
  up)
    mkdir -p "$HERE/k9s"; cp demo/k9s-views.yaml "$HERE/k9s/views.yaml"
    if ! kwokctl get clusters 2>/dev/null | grep -qx "$NAME"; then
      kwokctl create cluster --name "$NAME" --runtime binary --kubeconfig "$KUBECONFIG" --enable-crds Stage --wait 60s
    fi
    kubectl apply -f demo/stages.yaml >/dev/null
    kwokctl scale node --name "$NAME" --replicas 4 >/dev/null
    python3 fleet.py render demo/agents.toml | kubectl apply -f - >/dev/null
    [ -n "${NO_UI:-}" ] && exit 0
    launch & trap 'kill %1 2>/dev/null || true' EXIT
    k9s -c pods --headless --logoless --crumbsless -r 1 ;;
  down) kwokctl delete cluster --name "$NAME"; rm -rf "$HERE" ;;
  *) sed -n '2,5p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
