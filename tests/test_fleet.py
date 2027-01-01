import hashlib
import hmac
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "fleet"), str(ROOT / "image")]
import controller  # noqa: E402
import render  # noqa: E402
import run_agent  # noqa: E402
from cron import Cron, CronError  # noqa: E402
from kube import KubeError  # noqa: E402

NIGHT = 29_000_160 * 60  # a midnight, UTC


class FakeKube:
    """Enough of a cluster to test decisions. Jobs finish when a test says so."""

    def __init__(self, agents, **fleet):
        self.things = {"agents": {}, "tasks": {}, "jobs": {}, "pods": {}, "configmaps": {"fleet": {"data": {"fleet.json": json.dumps({**render.FLEET, **fleet})}}}}
        for name, spec in agents.items():
            self.things["agents"][name] = {"metadata": {"name": name}, "spec": {**render.DEFAULTS, "task": "t", **spec}}

    def list(self, kind, labels=""):
        key, _, value = labels.partition("=")
        return [t for t in json.loads(json.dumps(list(self.things[kind].values()))) if key != "job-name" or t["metadata"]["labels"]["job-name"] == value]

    def get(self, kind, name):
        if name not in self.things[kind]:
            raise KubeError(404, "not found")
        return self.things[kind][name]

    def create(self, kind, body):
        name = body["metadata"]["name"]
        if name in self.things[kind]:
            return False
        body["metadata"].update(uid=f"uid-{name}", creationTimestamp=f"{len(self.things[kind]):05d}")
        self.things[kind][name] = body
        return True

    def set_status(self, name, status):
        self.things["tasks"][name].setdefault("status", {}).update(status)

    def delete(self, kind, name):
        self.things[kind].pop(name, None)

    def logs(self, pod):
        return self.things["pods"][pod]["log"]

    def finish(self, name, said, ok=True):
        self.things["jobs"][name]["status"] = {"conditions": [{"type": "Complete" if ok else "Failed", "status": "True"}], "succeeded" if ok else "failed": 1}
        self.things["pods"][name] = {"metadata": {"name": name, "labels": {"job-name": name}, "creationTimestamp": "1"}, "log": "noise\n" + run_agent.MARK + json.dumps(said)}


class ControllerTest(unittest.TestCase):
    def setUp(self):
        quiet = redirect_stdout(StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        self.now = NIGHT

    def fleet(self, agents, **settings):
        self.kube = FakeKube(agents, **settings)
        return controller.Controller(self.kube, clock=lambda: self.now)

    def phases(self):
        return {n: t.get("status", {}).get("phase", "Queued") for n, t in self.kube.things["tasks"].items()}

    def test_schedule_runs_once_and_never_piles_up(self):
        c = self.fleet({"a": {"every": "*/10 * * * *"}})
        for _ in range(3):
            c.tick()
        self.assertEqual(list(self.phases().values()), ["Running"])
        self.now += 600
        c.tick()
        self.assertEqual(len(self.phases()), 1, "it's still running, so the next one is skipped")
        self.kube.finish(next(iter(self.phases())), {"result": "r", "dollars": 0.1})
        c.tick()
        self.now += 600
        c.tick()
        self.assertEqual(sorted(self.phases().values()), ["Running", "Succeeded"])

    def test_a_new_controller_carries_on(self):
        self.fleet({"a": {"every": "* * * * *"}}).tick()
        kube = self.kube
        c = controller.Controller(kube, clock=lambda: self.now)
        kube.finish(next(iter(self.phases())), {"result": "kept", "dollars": 0.1})
        c.tick()
        self.assertEqual([t["status"]["result"] for t in kube.things["tasks"].values()], ["kept"])

    def test_work_is_handed_over_once(self):
        c = self.fleet({"find": {"then": ["fix"]}, "fix": {}})
        c.add("find-1", "find", "you")
        c.tick()
        self.kube.finish("find-1", {"result": "line 4 is wrong", "patch": "+x", "dollars": 0.1})
        for _ in range(3):
            c.tick()
        given = [t["spec"] for t in self.kube.things["tasks"].values() if t["spec"]["agent"] == "fix"]
        self.assertEqual(len(given), 1)
        self.assertIn("line 4 is wrong", given[0]["input"])
        self.assertIn("+x", given[0]["input"])

    def test_two_agents_cant_pass_work_for_ever(self):
        c = self.fleet({"a": {"then": ["b"]}, "b": {"then": ["a"]}}, dollars_per_day=999)
        c.add("a-1", "a", "you")
        for _ in range(40):
            c.tick()
            for name, phase in self.phases().items():
                if phase == "Running":
                    self.kube.finish(name, {"result": "again", "dollars": 0.01})
        self.assertEqual(len(self.phases()), controller.DEEPEST + 1)

    def test_budget_counts_the_worst_case(self):
        c = self.fleet({n: {"dollars": 1, "retries": 1} for n in "abc"}, dollars_per_day=5, at_once=9)
        for n in "abc":
            c.add(f"{n}-1", n, "you")
        c.tick()
        self.assertEqual(sorted(self.phases().values()), ["Queued", "Running", "Running"])
        self.kube.finish("a-1", {"result": "", "dollars": 0.5})
        c.tick()
        self.assertEqual(self.phases()["c-1"], "Running", "what a didn't spend is free again")
        self.kube.finish("b-1", {"result": "no cost given", "dollars": None})
        c.tick()
        self.assertEqual(c.spent_today(), 1.5, "a tool that doesn't say its cost is charged its limit")
        self.now += 86400
        self.assertEqual(c.spent_today(), 0)

    def test_queue_order_and_limit(self):
        c = self.fleet({"low": {}, "high": {"priority": 5}, "mid": {"priority": 1}}, at_once=1)
        for n in ("low", "high", "mid"):
            c.add(f"{n}-1", n, "you")
        c.tick()
        self.assertEqual(self.phases(), {"low-1": "Queued", "high-1": "Running", "mid-1": "Queued"})

    def test_events_reach_the_right_agents(self):
        c = self.fleet({"a": {"on": ["broke"]}, "b": {"on": ["other"]}, "c": {"on": ["broke"], "paused": True}})
        self.assertEqual([n.split("-")[0] for n in c.event("broke", "log")], ["a"])

    def test_agents_are_boxed_in(self):
        c = self.fleet({"a": {"minutes": 2, "retries": 0}})
        c.add("a-1", "a", "you")
        c.tick()
        spec = self.kube.things["jobs"]["a-1"]["spec"]
        pod = spec["template"]["spec"]
        self.assertEqual((spec["activeDeadlineSeconds"], spec["backoffLimit"]), (120, 0))
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertTrue(pod["securityContext"]["runAsNonRoot"])
        self.assertEqual([e["name"] for e in pod["containers"][0]["env"] if "valueFrom" in e], ["ANTHROPIC_API_KEY"])

    def test_doors(self):
        c = self.fleet({"a": {"on": ["broke"]}})
        inside, outside = controller.serve(c, 0, False), controller.serve(c, 0, True, b"s3")
        for server in (inside, outside):
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

        def ask(server, path, body=None, **headers):
            try:
                with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{path}", body, {k.replace("_", "-"): v for k, v in headers.items()})) as reply:
                    return reply.status
            except urllib.error.HTTPError as exc:
                exc.close()
                return exc.code
        good = "sha256=" + hmac.new(b"s3", b"x", hashlib.sha256).hexdigest()
        self.assertEqual(ask(inside, "/"), 200)
        self.assertEqual(ask(inside, "/state.json", Host="evil.com"), 404)
        self.assertEqual(ask(inside, "/run/a", b""), 403, "a web page can't press Run")
        self.assertEqual(ask(inside, "/run/a", b"", X_Fleet="1"), 200)
        self.assertEqual(ask(outside, "/state.json"), 404)
        self.assertEqual(ask(outside, "/events/broke", b"x"), 403)
        self.assertEqual(ask(outside, "/events/broke", b"x", X_Hub_Signature_256=good), 200)
        self.assertEqual(ask(outside, "/run/a", b"x", X_Hub_Signature_256=good), 403)


class FileTest(unittest.TestCase):
    def load(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".toml") as f:
            f.write(text)
            f.flush()
            return render.load(Path(f.name))

    def test_mistakes_are_explained(self):
        for text, why in (('[agents.X]\ntask = "t"', "lowercase"), ("[agents.a]\n", "needs a `task`"), ('[agents.a]\ntask = "t"\ndollar = 1', "unknown setting `dollar`"), ('[agents.a]\ntask = "t"\nevery = "daily"', "five parts"),
                          ('[agents.a]\ntask = "t"\nthen = ["b"]', "isn't an agent here"), ('[agents.a]\ntask = "t"\nprovider = "grok"', "shell = true"), ('[agents.a]\ntask = "t"\nminutes = "5"', "wrong kind"), ("", "no [agents"), ('[fleet]\nat_once = 0\n[agents.a]\ntask="t"', "above zero")):
            with self.subTest(why), self.assertRaises(render.FleetError) as caught:
                self.load(text)
            self.assertIn(why, str(caught.exception))

    def test_shipped_files_are_right(self):
        render.load(ROOT / "agents.toml")
        _, demo = render.load(ROOT / "demo/agents.toml")
        self.assertEqual(set(demo), set(json.loads((ROOT / "demo/results.json").read_text())))

    def test_cron(self):
        due = lambda text, minute: Cron(text).due(NIGHT // 60 + minute)  # noqa: E731
        self.assertTrue(due("0 0 * * *", 0) and due("*/10 * * * *", 20) and due("5,10-12 * * * *", 11) and due("30 2 * * *", 150))
        self.assertFalse(due("0 0 * * *", 1) or due("*/10 * * * *", 5) or due("0 2 * * *", 0))
        self.assertEqual(sum(due("0 0 * * 7", d * 1440) for d in range(7)), 1)
        for bad in ("* * * *", "60 * * * *", "a * * * *", "*/0 * * * *", "9-3 * * * *"):
            with self.assertRaises(CronError):
                Cron(bad)


class AgentTest(unittest.TestCase):
    def test_no_shell_unless_allowed(self):
        env = {"PROVIDER": "claude", "DOLLARS": "0.5"}
        self.assertIn("--strict-mcp-config", run_agent.build(env, "x"))
        self.assertNotIn("Bash", " ".join(run_agent.build(env, "p")))
        self.assertIn("Bash", " ".join(run_agent.build({**env, "SHELL_ALLOWED": "1"}, "p")))
        self.assertIn("read-only", run_agent.build({**env, "PROVIDER": "chatgpt"}, "p"))
        with self.assertRaises(SystemExit):
            run_agent.build({**env, "PROVIDER": "grok"}, "p")

    def test_reading_each_tool(self):
        self.assertEqual(run_agent.read("claude", '{"result": "hi", "total_cost_usd": 0.2}'), ("hi", 0.2, ""))
        self.assertEqual(run_agent.read("gemini", '{"response": "hi", "stats": {}}'), ("hi", None, ""))
        self.assertEqual(run_agent.read("chatgpt", '{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n')[0], "hi")
        self.assertEqual(run_agent.read("claude", '{"result": "broke", "is_error": true}')[2], "broke")

    def test_a_whole_go_with_a_stand_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            for args in (["init", "-q", str(repo)], ["-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "s"]):
                subprocess.run(["git", *args], check=True)
            fake = Path(tmp) / "claude"
            fake.write_text(f"#!{sys.executable}\nimport sys, json\nopen('new.txt', 'w').write('hello\\n')\nprint(json.dumps({{'result': sys.stdin.read()[-40:], 'total_cost_usd': 0.03}}))\n")
            fake.chmod(0o755)
            run = subprocess.run([sys.executable, str(ROOT / "image/run_agent.py")], cwd=tmp, capture_output=True, text=True,
                                 env={"PATH": f"{tmp}:/usr/bin:/bin:/opt/homebrew/bin", "PROVIDER": "claude", "TASK": "do it", "INPUT": "because", "REPO": str(repo), "DOLLARS": "0.5", "EDIT": "1"})
            out = json.loads(run.stdout.split(run_agent.MARK)[1])
            self.assertEqual((run.returncode, out["dollars"]), (0, 0.03), run.stderr)
            self.assertIn("because", out["result"])
            self.assertIn("+hello", out["patch"])


if __name__ == "__main__":
    unittest.main()
