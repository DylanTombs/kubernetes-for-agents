#!/usr/bin/env python3
"""Turn agents.toml into Kubernetes CronJobs. Python 3.11+, nothing to install.

  fleet.py render [agents.toml]    print the YAML (JSON, which kubectl also reads)
  fleet.py names  [agents.toml]    list the agents
"""
import json
import re
import sys
import tomllib
from pathlib import Path

NEEDED = {"every": str, "task": str}
DEFAULTS = {"image": "agent:local", "minutes": 15, "retries": 1, "dollars": 0.5, "model": "sonnet", "repo": ""}
NAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,40}[a-z0-9])?")


class FleetError(Exception):
    """A mistake in agents.toml, shown without a traceback."""


def load(path: Path) -> dict:
    try:
        doc = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise FleetError(f"can't read {path}: {exc}") from exc
    agents = {name: {**DEFAULTS, **doc.get("defaults", {}), **spec} for name, spec in doc.get("agents", {}).items()}
    if not agents:
        raise FleetError(f"no [agents.<name>] blocks in {path}")
    for name, spec in agents.items():
        check(name, spec)
    return agents


def check(name: str, a: dict) -> None:
    if not NAME.fullmatch(name):
        raise FleetError(f"{name}: use lowercase letters, digits and dashes, 42 at most")
    unknown = set(a) - set(NEEDED) - set(DEFAULTS)
    if unknown:
        raise FleetError(f"{name}: unknown setting {', '.join(sorted(unknown))}")
    for key in NEEDED:
        if not isinstance(a.get(key), str) or not a[key].strip():
            raise FleetError(f"{name}: needs `{key}`")
    if len(a["every"].split()) != 5:
        raise FleetError(f"{name}: `every` needs five parts, like \"*/10 * * * *\"")
    for key, low in (("minutes", 1), ("retries", 0), ("dollars", 0.01)):
        if isinstance(a[key], bool) or not isinstance(a[key], (int, float)) or a[key] < low:
            raise FleetError(f"{name}: `{key}` must be a number, {low} or more")


def cronjob(name: str, a: dict) -> dict:
    env = {"TASK": a["task"], "REPO": a["repo"], "MODEL": a["model"], "MAX_DOLLARS": str(a["dollars"])}
    container = {
        "name": "agent", "image": a["image"], "imagePullPolicy": "IfNotPresent",
        "env": [{"name": k, "value": v} for k, v in env.items()]
        + [{"name": "ANTHROPIC_API_KEY", "valueFrom": {"secretKeyRef": {"name": "agent-key", "key": "ANTHROPIC_API_KEY"}}}],
        "resources": {"requests": {"cpu": "250m", "memory": "512Mi"}, "limits": {"cpu": "1", "memory": "2Gi"}},
        "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
    }
    pod = {
        "restartPolicy": "Never",                # every retry starts clean, in a new pod
        "automountServiceAccountToken": False,   # an agent gets no access to the cluster itself
        "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "seccompProfile": {"type": "RuntimeDefault"}},
        "containers": [container],
    }
    return {
        "apiVersion": "batch/v1", "kind": "CronJob", "metadata": {"name": name, "labels": {"fleet": "agents"}},
        "spec": {
            "schedule": a["every"],
            "concurrencyPolicy": "Forbid",       # never two copies of the same agent
            "startingDeadlineSeconds": 120, "successfulJobsHistoryLimit": 3, "failedJobsHistoryLimit": 3,
            "jobTemplate": {"spec": {
                "activeDeadlineSeconds": int(a["minutes"] * 60), "backoffLimit": int(a["retries"]),
                "template": {"metadata": {"labels": {"fleet": "agents", "agent": name.split("-")[0]}}, "spec": pod},
            }},
        },
    }


def main(argv: list) -> int:
    if not argv or argv[0] not in ("render", "names"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        agents = load(Path(argv[1] if len(argv) > 1 else "agents.toml"))
    except FleetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if argv[0] == "names":
        print("\n".join(agents))
    else:
        print(json.dumps({"apiVersion": "v1", "kind": "List", "items": [cronjob(n, a) for n, a in agents.items()]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
