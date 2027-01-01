import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet  # noqa: E402


class FleetTest(unittest.TestCase):
    def load(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".toml") as f:
            f.write(text)
            f.flush()
            return fleet.load(Path(f.name))

    def test_agent_gets_its_limits(self):
        a = self.load('[defaults]\nminutes = 5\n[agents.claude-x]\nevery = "* * * * *"\ntask = "t"\nretries = 0\n')
        job = fleet.cronjob("claude-x", a["claude-x"])["spec"]
        self.assertEqual(job["concurrencyPolicy"], "Forbid")
        self.assertEqual(job["jobTemplate"]["spec"]["activeDeadlineSeconds"], 300)
        self.assertEqual(job["jobTemplate"]["spec"]["backoffLimit"], 0)

    def test_mistakes_are_explained(self):
        for text, message in (('[agents.X]\nevery = "* * * * *"\ntask = "t"', "lowercase"), ('[agents.a]\ntask = "t"', "needs `every`"),
                              ('[agents.a]\nevery = "daily"\ntask = "t"', "five parts"), ('[agents.a]\nevery = "* * * * *"\ntask = "t"\ndollar = 1', "unknown setting dollar"),
                              ('[agents.a]\nevery = "* * * * *"\ntask = "t"\nminutes = 0', "`minutes`"), ("", "no [agents")):
            with self.subTest(message), self.assertRaises(fleet.FleetError) as caught:
                self.load(text)
            self.assertIn(message, str(caught.exception))

    def test_shipped_files_load(self):
        for name in ("agents.toml", "demo/agents.toml"):
            self.assertTrue(fleet.load(Path(fleet.__file__).parent / name))


if __name__ == "__main__":
    unittest.main()
