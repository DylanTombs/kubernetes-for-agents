# Kubernetes for agents

Run a fleet of AI agents on a schedule. Each one starts on time in its own container, gets stopped if it's stuck, retried if it crashes, and can only spend what you allow.

![Agents starting, finishing and crashing in the Kubernetes dashboard](docs/demo.gif)

*The demo fleet, sped up. Kubernetes and the dashboard are real. The machines and the agents' work are simulated, and Clawd was added in the edit.*

Kubernetes already does this for normal software. This repo is the small bit in between: you describe your agents in [one file](agents.toml), and it turns them into Kubernetes jobs.

## Try the demo (free)

No Docker, no API key, and nothing calls a model.

```bash
brew install kwok kubectl k9s
git clone https://github.com/DylanTombs/kubernetes-for-agents.git && cd kubernetes-for-agents
./demo.sh
```

You'll see agents come in as Pending, turn Running, then Complete. The Grok one is set to crash, so you can see what that looks like. Press ctrl-c to leave, then `./demo.sh down` to delete it.

## Run real agents

You need [Docker](https://docs.docker.com/get-started/get-docker/) running, [kind](https://kind.sigs.k8s.io) and [kubectl](https://kubernetes.io/docs/tasks/tools/), Python 3.11 or later, and an Anthropic API key. **This spends real money**, so start with one agent.

1. Edit [agents.toml](agents.toml). Each agent is a few lines:

   ```toml
   [agents.claude-review-prs]
   every = "*/15 * * * *"
   repo = "https://github.com/you/your-project"
   task = "Review the last commit. List real problems with file and line, or say there are none."
   dollars = 0.50
   ```

2. Start it, and run one now instead of waiting:

   ```bash
   export ANTHROPIC_API_KEY=...
   ./fleet.sh up
   ./fleet.sh now claude-review-prs
   ./fleet.sh logs claude-review-prs
   ```

3. `./fleet.sh pause` stops new ones starting. `./fleet.sh down` deletes everything.

## What keeps them under control

| Problem | What handles it |
|---|---|
| It gets stuck | `minutes`: Kubernetes kills it when the time is up |
| It crashes | `retries`: a fresh container tries again, then gives up |
| It's still going when the next one is due | the new one is skipped, so you never get two copies |
| It spends too much | `dollars`: Claude Code stops at the limit, for each go |
| It tries something it shouldn't | its own container, not root, with no access to the cluster |

A retry is a new go with its own limit, so the most a run can cost is `dollars` times one more than `retries`.

**What it doesn't do:** these agents can run commands and reach the internet, and they hold your API key. Only point them at code you trust. They read public repos and print their answer. They can't push or open PRs unless you give them a way to.

## How it works

```
agents.toml ──► fleet.py ──► CronJob ──► Job ──► Pod ──► claude -p "your task"
 you edit this   checks it    the schedule  one go  a container
```

- [fleet.py](fleet.py) turns the file into CronJobs. This is the part to read first.
- [image/](image) is the container: git, Python and Claude Code.
- [demo/stages.yaml](demo/stages.yaml) tells the simulator how long fake agents take, and that Grok crashes.

To use another model's agent, build an image that reads `TASK` and `REPO`, and set `image` for that agent.

## Where to take it

- Send each answer somewhere useful, like Slack or a GitHub issue.
- Start an agent when something happens, such as a failed build, instead of on a timer.
- Use [Agent Sandbox](https://github.com/kubernetes-sigs/agent-sandbox), the Kubernetes project for agents that need to stay alive, keep files and run code you don't trust.

Simulated machines by [kwok](https://kwok.sigs.k8s.io), whose default stages `demo/stages.yaml` is based on (Apache-2.0). Dashboard by [k9s](https://k9scli.io).

[MIT](LICENSE)
