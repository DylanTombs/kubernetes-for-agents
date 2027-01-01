#!/usr/bin/env python3
"""Check agents.toml and turn it into Agent objects. Python 3.11+, nothing to install.

  render.py yaml  [agents.toml]    what gets sent to Kubernetes (JSON, which kubectl also reads)
  render.py names [agents.toml]    list the agents
  render.py keys  [agents.toml]    which API keys they need
"""
import json
import re
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cron import Cron, CronError  # noqa: E402

API = "fleet.dylantombs.github.io/v1"
KEYS = {"claude": "ANTHROPIC_API_KEY", "chatgpt": "CODEX_API_KEY", "gemini": "GEMINI_API_KEY", "grok": "XAI_API_KEY"}
DEFAULTS = {"provider": "claude", "minutes": 15, "retries": 1, "dollars": 0.5, "priority": 0, "edit": False, "shell": False, "paused": False}
TYPES = {"task": str, "provider": str, "model": str, "repo": str, "image": str, "every": str, "on": list, "then": list,
         "minutes": (int, float), "retries": int, "dollars": (int, float), "priority": int, "edit": bool, "shell": bool, "paused": bool}
FLEET = {"at_once": 3, "dollars_per_day": 5.0, "keep": 50}
NAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,28}[a-z0-9])?")
EVENT = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")


class FleetError(Exception):
    """A mistake in agents.toml, shown without a traceback."""


def load(path: Path) -> tuple:
    """(fleet settings, {name: agent})"""
    try:
        doc = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise FleetError(f"can't read {path}: {exc}") from exc
    fleet = {**FLEET, **doc.get("fleet", {})}
    if set(fleet) != set(FLEET) or any(isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 for v in fleet.values()):
        raise FleetError(f"[fleet] takes {', '.join(FLEET)}, each a number above zero")
    agents = {name: {**DEFAULTS, **doc.get("defaults", {}), **spec} for name, spec in doc.get("agents", {}).items()}
    if not agents:
        raise FleetError(f"no [agents.<name>] blocks in {path}")
    for name, spec in agents.items():
        check(name, spec, set(agents))
    return fleet, agents


def check(name: str, a: dict, names: set) -> None:
    def no(why):
        raise FleetError(f"{name}: {why}")
    if not NAME.fullmatch(name):
        no("use lowercase letters, digits and dashes, 30 at most")
    for key, value in a.items():
        if key not in TYPES:
            no(f"unknown setting `{key}`")
        if not isinstance(value, TYPES[key]) or (isinstance(value, bool) and TYPES[key] is not bool):
            no(f"`{key}` is the wrong kind of value")
    if not a.get("task", "").strip():
        no("needs a `task`")
    if a["provider"] not in KEYS:
        no(f"`provider` must be one of {', '.join(KEYS)}")
    if a["minutes"] < 1 or not 0 <= a["retries"] <= 5 or a["dollars"] < 0.01:
        no("`minutes` must be 1 or more, `retries` 0 to 5 and `dollars` 0.01 or more")
    if a["provider"] == "grok" and not a["shell"]:
        no("Grok's tool can only run unattended with everything allowed, so it needs `shell = true`")
    if "every" in a:
        try:
            Cron(a["every"])
        except CronError as exc:
            no(f"`every`: {exc}")
    for other in a.get("then", []):
        if other not in names:
            no(f"`then` names {other}, which isn't an agent here")
    for event in a.get("on", []):
        if not isinstance(event, str) or not EVENT.fullmatch(event):
            no(f"`on`: {event!r} isn't a good event name")
    if not any(a.get(k) for k in ("every", "on")) and a.get("paused"):
        no("is paused and nothing starts it")


def objects(fleet: dict, agents: dict) -> dict:
    items = [{"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "fleet", "labels": {"fleet": "config"}}, "data": {"fleet.json": json.dumps(fleet)}}]
    items += [{"apiVersion": API, "kind": "Agent", "metadata": {"name": n, "labels": {"fleet": "config"}}, "spec": a} for n, a in agents.items()]
    return {"apiVersion": "v1", "kind": "List", "items": items}


def main(argv: list) -> int:
    if not argv or argv[0] not in ("yaml", "names", "keys"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        fleet, agents = load(Path(argv[1] if len(argv) > 1 else "agents.toml"))
    except FleetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if argv[0] == "yaml":
        print(json.dumps(objects(fleet, agents), indent=2))
    else:
        print("\n".join(agents if argv[0] == "names" else sorted({KEYS[a["provider"]] for a in agents.values()})))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
