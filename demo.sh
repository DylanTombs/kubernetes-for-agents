#!/usr/bin/env bash
# A whole fleet with nothing to pay: real Kubernetes, and made-up machines and agents. No Docker and no API key.
# Needs kwok, kubectl, k9s and Python 3.11+ (brew install kwok kubectl k9s).
#   ./demo.sh                  start it, open the dashboard and watch the pods (ctrl-c to leave)
#   ./demo.sh event NAME       tell it something happened, such as tests-failed. Use a second terminal
#   ./demo.sh tasks            the queue
#   ./demo.sh down             delete it (the download is kept in .demo/ for next time)
set -euo pipefail
cd "$(dirname "$0")"
NAME=agents-demo; HERE="$PWD/.demo"; PORT=${PORT:-8080}; PROXY=${PROXY:-8799}
export KWOK_WORKDIR="$HERE/kwok" KUBECONFIG="$HERE/kubeconfig" K9S_CONFIG_DIR="$HERE/k9s"
for c in kwokctl kubectl python3; do command -v "$c" >/dev/null || { echo "error: $c isn't installed" >&2; exit 1; }; done

up() {
  mkdir -p "$HERE/k9s"; cp demo/k9s-views.yaml "$HERE/k9s/views.yaml"
  if ! kwokctl get clusters 2>/dev/null | grep -qx "$NAME"; then
    kwokctl create cluster --name "$NAME" --runtime binary --kubeconfig "$KUBECONFIG" --enable-crds Stage --wait 60s
  fi
  kubectl apply -f demo/stages.yaml -f deploy/crds.yaml >/dev/null
  kubectl wait --for=condition=Established crd/agents.fleet.dylantombs.github.io crd/tasks.fleet.dylantombs.github.io --timeout=30s >/dev/null
  kwokctl scale node --name "$NAME" --replicas 4 >/dev/null
  python3 fleet/render.py yaml demo/agents.toml | kubectl apply -f - >/dev/null
}

case "${1:-up}" in
  up)
    up
    kubectl proxy --port "$PROXY" >/dev/null & proxy=$!
    python3 -u fleet/controller.py --proxy "http://127.0.0.1:$PROXY" --port "$PORT" --demo demo/results.json >"$HERE/controller.log" 2>&1 & fleet=$!
    trap 'kill $proxy $fleet 2>/dev/null || true' EXIT
    echo "dashboard: http://localhost:$PORT"
    if [ -n "${NO_UI:-}" ] || ! command -v k9s >/dev/null; then wait $fleet; else
      command -v open >/dev/null && { sleep 2; open "http://localhost:$PORT"; }
      k9s -c pods --headless --logoless --crumbsless -r 1
    fi ;;
  event) curl -sf -X POST -H 'X-Fleet: 1' -d "${3:-}" "http://localhost:$PORT/events/${2:?which event?}"; echo ;;
  tasks) kubectl get tasks --sort-by=.metadata.creationTimestamp ;;
  down) kwokctl delete cluster --name "$NAME"; rm -rf "$HERE/kubeconfig" "$HERE/k9s" "$HERE/controller.log" ;;
  *) sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
