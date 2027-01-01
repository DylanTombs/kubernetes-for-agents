# Kubernetes for agents

Run a fleet of AI agents the way companies run software. They start on a schedule or when something happens, hand work to each other, retry when they crash, and stop at a daily budget. Claude, ChatGPT, Gemini and Grok can all be in the same fleet.

![The dashboard: seven agents, what each one is doing, and what the finished ones said](docs/dashboard.png)

*The demo fleet. Kubernetes, the queue and the dashboard are real. The machines and the agents' answers are made up.*

## Try the demo (free)

No Docker, no API key, and nothing calls a model. A minute passes every second, so there's always something happening.

```bash
brew install kwok kubectl k9s
git clone https://github.com/DylanTombs/kubernetes-for-agents.git && cd kubernetes-for-agents
./demo.sh
```

The first start takes about a minute. Then, in a second terminal, break something and watch an agent pick it up:

```bash
./demo.sh event tests-failed
```

`./demo.sh down` deletes it.

## Run real agents

You need [Docker](https://docs.docker.com/get-started/get-docker/) running, [kind](https://kind.sigs.k8s.io), [kubectl](https://kubernetes.io/docs/tasks/tools/), Python 3.11 or later, and an API key for each provider you use. **This spends real money**, so start with one agent and a small budget.

1. Describe your fleet in [agents.toml](agents.toml). Here, one agent finds a problem, a second fixes it, and a third checks the fix:

   ```toml
   [fleet]
   at_once = 3
   dollars_per_day = 5.00

   [agents.find-problems]
   every = "0 2 * * *"
   task = "Read the last day of commits. Find the one most likely to cause a bug."
   then = ["fix-problem"]

   [agents.fix-problem]
   task = "Fix the problem described in the input. Keep it small and add a test."
   edit = true
   then = ["check-fix"]
   ```

2. Start it, and run one now:

   ```bash
   export ANTHROPIC_API_KEY=...
   ./fleet.sh up
   ./fleet.sh run find-problems
   ./fleet.sh dashboard
   ```

3. Read what came back with `./fleet.sh result TASK`, or get the change with `./fleet.sh patch TASK`. `./fleet.sh stop` stops everything, and `./fleet.sh down` deletes it.

Change `agents.toml` and run `./fleet.sh apply` to update the fleet.

## What each setting does

| Setting | What it does |
|---|---|
| `every` | Runs on a schedule, in [cron](https://crontab.guru) format and UTC |
| `on` | Runs when something happens, such as `tests-failed` |
| `then` | Hands the result, and any change, to another agent |
| `priority` | Goes ahead of other work in the queue |
| `minutes`, `retries`, `dollars` | Limits for one go. Kubernetes enforces the time, and Claude Code stops at the dollars |
| `dollars_per_day`, `at_once` | Limits for the whole fleet |
| `edit` | Lets it change files in its own copy of the repo |
| `shell` | Lets it run commands. Off unless you turn it on |
| `provider`, `model` | `claude`, `chatgpt`, `gemini` or `grok` |

## How it works

```
 schedule ─┐
 event ────┼─► task ─► queue ─► budget ok? ─► Job ─► agent in its own container
 you ──────┤                                                     │
           └────────────── then ◄── result saved ◄───────────────┘
```

Agents and tasks are real Kubernetes objects, so `kubectl get agents` and `kubectl get tasks` work. The [controller](fleet/controller.py) is the part to read. Every second it looks at the cluster and does whatever is missing, which is how Kubernetes itself works. It keeps nothing in memory, so you can kill it halfway and the next one carries on.

- **The budget counts the worst case.** A task only starts if the day's money covers every retry. Only Claude Code reports what it spent, so the others are charged their full limit.
- **An agent never runs next to itself,** and work is handed on six times at most, so two agents can't go round in circles.
- **Agents are boxed in:** their own container, not root, no access to the cluster, and only their own API key. The controller can't read the keys at all.

| File | What it is |
|---|---|
| [fleet/](fleet) | The controller, the schedules, the dashboard and the `agents.toml` check |
| [image/](image) | The agents' container, and how each provider is run |
| [deploy/](deploy) | The new Kubernetes objects, and what the controller may do |

## Events from GitHub

Webhooks signed GitHub's way work as they are. Make a secret, restart the controller, and send them to `/events/NAME` on port 8081:

```bash
kubectl create secret generic fleet-webhook --from-literal=secret=SOMETHING_LONG
kubectl rollout restart deployment/fleet
```

Getting a public address to your laptop is up to you. Without the secret, that port never opens.

## Before you trust it

- Agents can reach the internet and hold an API key. With `shell = true`, one that's been tricked by something it read could send that key somewhere. Use keys with a low spending limit, and only point agents at code you trust.
- They print their answer and their change. They can't push or open PRs.
- Grok's tool only runs unattended with everything allowed, so it needs `shell = true`.
- This is for learning, on one computer. For agents that stay alive, keep files or run code you don't trust, look at [Agent Sandbox](https://github.com/kubernetes-sigs/agent-sandbox), the Kubernetes project for that.

Tests: `python3 -m unittest discover -s tests`. Simulated machines by [kwok](https://kwok.sigs.k8s.io), whose default stages `demo/stages.yaml` is based on (Apache-2.0). [MIT](LICENSE)
