#!/usr/bin/env python3
"""The fleet's controller. It keeps a queue of tasks, and decides which agent runs next, when, and for how much.

Each second it looks at what's in the cluster and does whatever is missing:
  1. adds tasks that are due, from schedules and events
  2. collects finished ones, saves the result and hands it to the next agent
  3. starts queued ones, up to the limit on how many at once and how much a day
Nothing is remembered in here. If it stops, the next one picks up from the cluster.

  controller.py                                  inside the cluster
  controller.py --proxy http://127.0.0.1:8001    outside it, through `kubectl proxy`
"""
import argparse
import hashlib
import hmac
import json
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cron import Cron, CronError  # noqa: E402
from kube import Kube, KubeError  # noqa: E402
from render import API, KEYS  # noqa: E402

DEEPEST = 6  # hand-overs in a row, so two agents can't pass work back and forth for ever
MARK = "===FLEET-RESULT==="
MOST = 60_000


def note(text: str) -> None:
    print(f"{time.strftime('%H:%M:%S')}  {text}", flush=True)


def worst_cost(agent: dict) -> float:
    """The most a task can spend: every go has its own limit."""
    return agent["dollars"] * (agent["retries"] + 1)


def job_for(task: dict, agent: dict, demo: dict | None) -> dict:
    """The Kubernetes Job for one task: one container, no access to the cluster, and a time limit."""
    name, spec = task["metadata"]["name"], task["spec"]
    provider = agent["provider"]
    env = {"PROVIDER": provider, "TASK": agent["task"], "INPUT": spec.get("input", ""), "REPO": agent.get("repo", ""), "MODEL": agent.get("model", ""),
           "DOLLARS": str(agent["dollars"]), "EDIT": str(int(agent["edit"])), "SHELL_ALLOWED": str(int(agent["shell"]))}
    container = {
        "name": "agent", "image": agent.get("image") or "fleet-agent:local", "imagePullPolicy": "IfNotPresent",
        "env": [{"name": k, "value": v} for k, v in env.items()]
        + [{"name": KEYS[provider], "valueFrom": {"secretKeyRef": {"name": "agent-keys", "key": KEYS[provider]}}}],  # only its own key
        "resources": {"requests": {"cpu": "250m", "memory": "512Mi"}, "limits": {"cpu": "1", "memory": "2Gi"}},
        "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
        "terminationMessagePolicy": "FallbackToLogsOnError",
    }
    labels = {"fleet": "task", "agent": spec["agent"], "provider": provider}
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": name, "labels": labels, "ownerReferences": [{"apiVersion": API, "kind": "Task", "name": name, "uid": task["metadata"]["uid"]}]},
        "spec": {
            "activeDeadlineSeconds": int(agent["minutes"] * 60), "backoffLimit": agent["retries"],
            "template": {"metadata": {"labels": labels, **({"annotations": demo} if demo else {})}, "spec": {
                "restartPolicy": "Never",              # every retry starts clean, in a new pod
                "automountServiceAccountToken": False,
                "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "seccompProfile": {"type": "RuntimeDefault"}},
                "containers": [container],
            }},
        },
    }


def job_state(job: dict) -> tuple:
    """(Succeeded, Failed or None, why)"""
    for c in job.get("status", {}).get("conditions") or []:
        if c["status"] == "True" and c["type"] in ("Complete", "Failed"):
            late = c.get("reason") == "DeadlineExceeded"
            return ("Succeeded" if c["type"] == "Complete" else "Failed"), ("ran out of time" if late else c.get("message", ""))
    return None, ""


class Controller:
    def __init__(self, kube, demo: dict | None = None, clock=time.time):
        self.kube, self.demo, self.clock = kube, demo, clock
        self.state, self.lock, self.last_minute = {}, threading.Lock(), None

    def minute(self) -> int:
        return int(self.clock() // 60)

    # looking
    def look(self) -> None:
        self.agents = {a["metadata"]["name"]: a["spec"] for a in self.kube.list("agents")}
        self.tasks = {t["metadata"]["name"]: t for t in self.kube.list("tasks")}
        self.fleet = json.loads(self.kube.get("configmaps", "fleet")["data"]["fleet.json"])

    def phase(self, task: dict) -> str:
        return task.get("status", {}).get("phase", "Queued")

    def in_phase(self, *phases: str) -> list:
        return [t for t in self.tasks.values() if self.phase(t) in phases]

    def set(self, task: dict, **status) -> None:
        self.kube.set_status(task["metadata"]["name"], status)
        task["status"] = {**task.get("status", {}), **status}

    # 1. adding tasks
    def add(self, name: str, agent: str, cause: str, given: str = "", depth: int = 0) -> bool:
        """Names are worked out from the cause, so the same schedule or hand-over can't be added twice."""
        body = {"apiVersion": API, "kind": "Task", "metadata": {"name": name, "labels": {"agent": agent}}, "spec": {"agent": agent, "cause": cause, "input": given[:MOST], "depth": depth}}
        made = self.kube.create("tasks", body)
        if made:
            note(f"queued {name} ({cause})")
        return made

    def schedules(self) -> None:
        now = self.minute()
        first = max(now - 5, (self.last_minute or now - 1) + 1)  # catch up after a short stop, never after a long one
        waiting = {t["spec"]["agent"] for t in self.in_phase("Queued", "Running")}
        for name, a in self.agents.items():
            if not a.get("every") or a.get("paused") or name in waiting:
                continue
            try:
                due = [m for m in range(first, now + 1) if Cron(a["every"]).due(m)]
            except CronError as exc:
                note(f"{name}: {exc}")
                continue
            if due:
                self.add(f"{name}-{due[-1]}", name, "schedule")
        self.last_minute = now

    def event(self, event: str, given: str) -> list:
        """Something happened outside: queue every agent that asked to hear about it."""
        stamp = hashlib.sha256(f"{event}{given}{time.time_ns()}".encode()).hexdigest()[:8]
        heard = [a["metadata"]["name"] for a in self.kube.list("agents") if event in a["spec"].get("on", []) and not a["spec"].get("paused")]
        return [n for n in heard if self.add(f"{n}-e{stamp}", n, f"event: {event}", given)]

    # 2. collecting
    def outcome(self, name: str) -> dict:
        """What the agent said, from its log. The pod's last message is the backup, as logs can be gone."""
        pods = sorted(self.kube.list("pods", f"job-name={name}"), key=lambda p: p["metadata"]["creationTimestamp"])
        spent, answer, last = 0.0, {}, ""
        for pod in pods:
            ended = [c.get("state", {}).get("terminated") or {} for c in pod.get("status", {}).get("containerStatuses") or []]
            last = (ended[0].get("message") or "").strip() if ended else last
            text = last
            if not self.demo:
                try:
                    text = self.kube.logs(pod["metadata"]["name"]) or last
                except KubeError:
                    pass
            try:
                said = json.loads(text.rsplit(MARK, 1)[-1])
            except ValueError:
                continue
            if isinstance(said, dict):
                spent += float(said.get("dollars") or 0)
                answer = {**said, "counted": said.get("dollars") is not None}
        return {"result": str(answer.get("result", ""))[:MOST], "patch": str(answer.get("patch", ""))[:MOST], "message": str(answer.get("error") or ("" if answer else last))[-2000:], "dollars": spent, "counted": answer.get("counted", False)}

    def collect(self) -> None:
        running = self.in_phase("Running")
        jobs = {j["metadata"]["name"]: j for j in self.kube.list("jobs", "fleet=task")} if running else {}
        for task in running:
            name, agent = task["metadata"]["name"], self.agents.get(task["spec"]["agent"])
            state, why = job_state(jobs[name]) if name in jobs else ("Failed", "its job was deleted")
            if not state:
                continue
            out = self.outcome(name)
            counted = out.pop("counted")
            if not counted and agent:  # no cost reported, so assume the most it was allowed
                goes = jobs.get(name, {}).get("status", {})
                out["dollars"] = agent["dollars"] * max(1, goes.get("failed", 0) + goes.get("succeeded", 0))
            self.set(task, phase=state, finished=self.clock(), **{**out, "message": out["message"] or ("" if state == "Succeeded" else why)})
            note(f"{name} {state.lower()}, ${out['dollars']:.2f}")

    def hand_over(self) -> None:
        """Give each finished task's result to the agents named in `then`. Safe to repeat, as the names are fixed."""
        for task in self.in_phase("Succeeded"):
            agent, depth = self.agents.get(task["spec"]["agent"]), task["spec"].get("depth", 0) + 1
            for other in (agent or {}).get("then", []):
                name = f"{other}-h{hashlib.sha256(task['metadata']['uid'].encode()).hexdigest()[:8]}"
                if name in self.tasks or other not in self.agents or self.agents[other].get("paused") or self.clock() - task["status"].get("finished", 0) > 600 * (60 if self.demo else 1):
                    continue
                if depth > DEEPEST:
                    note(f"{task['metadata']['name']}: stopped after {DEEPEST} hand-overs in a row")
                    continue
                patch = task["status"].get("patch")
                self.add(name, other, f"from {task['spec']['agent']}", task["status"].get("result", "") + (f"\n\nIts changes:\n{patch}" if patch else ""), depth)

    # 3. starting
    def spent_today(self) -> float:
        day = self.minute() // 1440
        return sum(t["status"].get("dollars", 0) for t in self.in_phase("Succeeded", "Failed") if t["status"].get("finished", 0) // 86400 == day)

    def start(self) -> None:
        running = self.in_phase("Running")
        held = sum(worst_cost(self.agents[t["spec"]["agent"]]) for t in running if t["spec"]["agent"] in self.agents)
        busy, room = {t["spec"]["agent"] for t in running}, self.fleet["dollars_per_day"] - self.spent_today() - held
        places = int(self.fleet["at_once"]) - len(running)
        queue = sorted(self.in_phase("Queued"), key=lambda t: (-self.agents.get(t["spec"]["agent"], {}).get("priority", 0), t["metadata"]["creationTimestamp"], t["metadata"]["name"]))
        for task in queue:
            name, agent = task["metadata"]["name"], self.agents.get(task["spec"]["agent"])
            if not agent:
                self.set(task, phase="Failed", finished=self.clock(), message=f"there's no agent called {task['spec']['agent']}")
            elif places < 1 or task["spec"]["agent"] in busy:  # an agent never runs next to itself
                continue
            elif worst_cost(agent) > room:
                if task.get("status", {}).get("message") != "waiting for budget":
                    self.set(task, phase="Queued", message="waiting for budget")
                    note(f"{name} is waiting: today's budget can't cover it")
            else:
                demo = self.demo and {"demo/result": json.dumps(self.demo.get(task["spec"]["agent"], {"result": "Done.", "dollars": 0.05}))}
                self.kube.create("jobs", job_for(task, agent, demo))
                self.set(task, phase="Running", started=self.clock(), message="")
                places, room, busy = places - 1, room - worst_cost(agent), busy | {task["spec"]["agent"]}
                note(f"started {name}")

    def tidy(self) -> None:
        """Keep the newest finished tasks, and everything that counts towards today's budget."""
        day = self.minute() // 1440
        done = sorted(self.in_phase("Succeeded", "Failed"), key=lambda t: -t["status"].get("finished", 0))
        for task in done[int(self.fleet["keep"]):]:
            if task["status"].get("finished", 0) // 86400 != day:
                self.kube.delete("tasks", task["metadata"]["name"])

    def tick(self) -> None:
        self.look()
        self.schedules()
        self.collect()
        self.look()
        self.hand_over()
        self.look()
        self.start()
        self.tidy()
        self.show()

    def show(self) -> None:
        def row(t):
            s = t.get("status", {})
            return {"name": t["metadata"]["name"], "agent": t["spec"]["agent"], "cause": t["spec"].get("cause", ""), "phase": self.phase(t), "created": t["metadata"]["creationTimestamp"],
                    **{k: s.get(k) for k in ("started", "finished", "dollars", "result", "patch", "message")}}
        tasks = sorted(map(row, self.tasks.values()), key=lambda t: (t["finished"] or 9e18, t["created"]), reverse=True)
        with self.lock:
            self.state = {"agents": self.agents, "tasks": tasks[:200], "fleet": self.fleet, "spent": round(self.spent_today(), 2), "now": self.clock(), "demo": bool(self.demo)}


def signed(secret: bytes, body: bytes, header: str) -> bool:
    """GitHub's way of signing webhooks, so its webhooks work as they are."""
    return hmac.compare_digest("sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest(), header or "")


def serve(controller: Controller, port: int, outside: bool, secret: bytes = b"") -> ThreadingHTTPServer:
    """The dashboard, on this machine only, or the public door for events, which needs a secret."""
    page = Path(__file__).with_name("page.html")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, code, kind, body):
            self.send_response(code)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def local(self):
            host, origin = self.headers.get("Host", ""), self.headers.get("Origin")
            return host.rsplit(":", 1)[0] in ("localhost", "127.0.0.1") and origin in (None, f"http://{host}")

        def do_GET(self):
            if outside or not self.local():
                return self.send(404, "text/plain", b"")
            if self.path == "/":
                return self.send(200, "text/html", page.read_bytes())
            if self.path == "/state.json":
                with controller.lock:
                    return self.send(200, "application/json", json.dumps(controller.state).encode())
            return self.send(404, "text/plain", b"")

        def do_POST(self):
            size = int(self.headers.get("Content-Length") or 0)
            if size > 200_000:
                return self.send(413, "text/plain", b"too big")
            body = self.rfile.read(size)
            kind, _, name = self.path.strip("/").partition("/")
            if outside:
                if kind != "events" or not signed(secret, body, self.headers.get("X-Hub-Signature-256", "")):
                    return self.send(403, "text/plain", b"")
            elif not self.local() or self.headers.get("X-Fleet") != "1":
                return self.send(403, "text/plain", b"")
            try:
                if kind == "events":
                    made = controller.event(name, body.decode(errors="replace"))
                elif kind == "run":
                    controller.kube.get("agents", name)
                    task = f"{name}-r{time.time_ns() // 1000 % 10**9}"
                    made = [task] if controller.add(task, name, "you", body.decode(errors="replace")) else []
                else:
                    return self.send(404, "text/plain", b"")
            except KubeError as exc:
                return self.send(400, "application/json", json.dumps({"error": str(exc)}).encode())
            return self.send(200, "application/json", json.dumps({"queued": made}).encode())

    server = ThreadingHTTPServer(("0.0.0.0" if outside else "127.0.0.1", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--proxy", help="address of `kubectl proxy`, to run outside the cluster")
    p.add_argument("--port", type=int, default=8080, help="the dashboard")
    p.add_argument("--events-port", type=int, default=8081, help="signed events from outside. Only opens if WEBHOOK_SECRET is set")
    p.add_argument("--demo", type=Path, help="a file of made-up results. A minute passes every second")
    args = p.parse_args(argv)
    began = time.time()
    clock = (lambda: began + (time.time() - began) * 60) if args.demo else time.time
    controller = Controller(Kube(args.proxy), json.loads(args.demo.read_text()) if args.demo else None, clock)
    serve(controller, args.port, outside=False)
    secret = os.environ.get("WEBHOOK_SECRET", "").encode()
    if secret:
        serve(controller, args.events_port, outside=True, secret=secret)
    note(f"dashboard on http://localhost:{args.port}" + (f", events on port {args.events_port}" if secret else ""))
    stop = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stop.set())
    while not stop.wait(1):
        try:
            controller.tick()
        except KubeError as exc:  # the cluster is busy or restarting: try again next time
            note(f"cluster: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
