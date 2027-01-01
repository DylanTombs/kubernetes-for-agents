#!/usr/bin/env bash
# Real agents on your laptop. Needs Docker running, kind, kubectl, Python 3.11+ and an API key for each provider you use.
#   ./fleet.sh up                     start the cluster, build the images and add your agents
#   ./fleet.sh apply                  after editing agents.toml
#   ./fleet.sh dashboard              open the dashboard at http://localhost:8080
#   ./fleet.sh run AGENT ["input"]    run one now
#   ./fleet.sh event NAME ["input"]   tell the fleet something happened
#   ./fleet.sh tasks                  the queue and what's finished
#   ./fleet.sh result TASK            what it said
#   ./fleet.sh patch TASK             what it changed, ready for `git apply`
#   ./fleet.sh stop                   stop every agent and start no more, until `apply`
#   ./fleet.sh down                   delete the cluster and everything in it
set -euo pipefail
cd "$(dirname "$0")"
NAME=agents
K=(kubectl --context "${FLEET_CONTEXT:-kind-$NAME}")
FILE=${AGENTS:-agents.toml}
need() { for c in "$@"; do command -v "$c" >/dev/null || { echo "error: $c isn't installed" >&2; exit 1; }; done; }

apply() {
  local yaml; yaml=$(python3 fleet/render.py yaml "$FILE")     # nothing is sent if the file has a mistake
  "${K[@]}" apply --prune -l fleet=config --prune-allowlist=core/v1/ConfigMap --prune-allowlist=fleet.dylantombs.github.io/v1/Agent -f - <<<"$yaml"
}
add() { # agent, cause, input
  python3 - "$@" <<'PY' | "${K[@]}" create -f -
import json, sys, time
agent, cause, given = sys.argv[1:4]
print(json.dumps({"apiVersion": "fleet.dylantombs.github.io/v1", "kind": "Task", "metadata": {"name": f"{agent}-r{time.time_ns() // 1000 % 10**9}", "labels": {"agent": agent}}, "spec": {"agent": agent, "cause": cause, "input": given}}))
PY
}
field() { "${K[@]}" get task "${1:?which task?}" -o json | python3 -c 'import json, sys; s = json.load(sys.stdin).get("status", {}); print(next((s[k] for k in sys.argv[1:] if s.get(k)), "nothing yet"))' "${@:2}"; }

case "${1:-}" in
  up)
    need docker kind kubectl python3
    docker info >/dev/null 2>&1 || { echo "error: Docker isn't running" >&2; exit 1; }
    keys=$(python3 fleet/render.py keys "$FILE")
    for k in $keys; do [ -n "${!k:-}" ] || { echo "error: set $k first" >&2; exit 1; }; done
    tools=$(python3 - "$FILE" <<'PY'
import sys; sys.path.insert(0, "fleet")
from pathlib import Path
from render import load
print(" ".join(sorted({a["provider"] for a in load(Path(sys.argv[1]))[1].values()})))
PY
)
    kind get clusters 2>/dev/null | grep -qx "$NAME" || kind create cluster --name "$NAME"
    docker build -q -t fleet-agent:local --build-arg TOOLS="$tools" image
    docker build -q -t fleet-controller:local -f deploy/Dockerfile .
    kind load docker-image fleet-agent:local fleet-controller:local --name "$NAME"
    for k in $keys; do printf '%s=%s\n' "$k" "${!k}"; done \
      | "${K[@]}" create secret generic agent-keys --from-env-file=/dev/stdin --dry-run=client -o yaml | "${K[@]}" apply -f -
    "${K[@]}" apply -f deploy/crds.yaml
    "${K[@]}" wait --for=condition=Established crd/agents.fleet.dylantombs.github.io crd/tasks.fleet.dylantombs.github.io --timeout=60s
    apply
    "${K[@]}" apply -f deploy/controller.yaml
    "${K[@]}" rollout restart deployment/fleet
    "${K[@]}" rollout status deployment/fleet --timeout=120s ;;
  apply) apply; "${K[@]}" scale deployment/fleet --replicas=1 2>/dev/null || true ;;
  dashboard) echo "http://localhost:8080 (ctrl-c to close)"; "${K[@]}" port-forward deployment/fleet 8080:8080 ;;
  run) "${K[@]}" get agent "${2:?which agent?}" >/dev/null; add "$2" "you" "${3:-}" ;;
  event)
    heard=$(python3 - "$FILE" "${2:?which event?}" <<'PY'
import sys; sys.path.insert(0, "fleet")
from pathlib import Path
from render import load
print("\n".join(n for n, a in load(Path(sys.argv[1]))[1].items() if sys.argv[2] in a.get("on", []) and not a["paused"]))
PY
)
    [ -n "$heard" ] || { echo "no agent is waiting for $2" >&2; exit 1; }
    for a in $heard; do add "$a" "event: $2" "${3:-}"; done ;;
  tasks) "${K[@]}" get tasks --sort-by=.metadata.creationTimestamp ;;
  result) field "${2:-}" result message ;;
  patch) field "${2:-}" patch ;;
  stop) "${K[@]}" scale deployment/fleet --replicas=0; "${K[@]}" delete jobs -l fleet=task ;;
  down) kind delete cluster --name "$NAME" ;;
  *) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
