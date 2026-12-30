import unittest, json, tempfile, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from live_model import ModelTracker


class Check(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.tracker = ModelTracker(self.folder)
        self.i = 0
        self.write("session_meta", source="vscode")

    def write(self, t, file="a", **d):
        self.i += 1
        with (self.folder / (file + ".jsonl")).open("a") as out:
            out.write(
                json.dumps(dict(timestamp=f"2026-12-30T07:00:{self.i:02}Z", type=t, payload=d))
                + "\n"
            )

    def first(self):
        self.write("turn_context", model="gpt-6.3-astra", turn_id="a")
        self.write("token_usage_record", model="gpt-6.2-astra", turn_id="a")

    def test_mismatch(self):
        self.first()
        r = self.tracker.poll()
        self.assertNotEqual(r["reported"], r["requested"])
        self.assertIsNone(r["route"])
        self.write("event_msg", type="model_reroute", to_model="gpt-6.2-astra", turn_id="a")
        self.assertEqual(self.tracker.poll()["route"], "gpt-6.2-astra")

    def test_skip(self):
        self.first()
        self.write("session_meta", "b", source={"subagent": "guardian"})
        self.write("turn_context", "b", model="codex-auto-review", turn_id="b")
        self.assertEqual(self.tracker.poll()["requested"], "gpt-6.3-astra")

    def test_new_turn(self):
        self.first()
        self.tracker.poll()
        self.write("turn_context", model="gpt-6.2-sol", turn_id="b")
        self.write("token_usage_record", model="gpt-6.2-astra", turn_id="a")
        r = self.tracker.poll()
        self.assertIsNone(r["reported"])
        self.assertEqual(r["requested"], "gpt-6.2-sol")
        self.write("event_msg", type="task_complete", turn_id="b")
        self.assertFalse(self.tracker.poll()["active"])

    def test_missing(self):
        self.assertIsNone(self.tracker.poll()["requested"])

    def test_concurrent(self):
        self.first()
        self.write("session_meta", "c", source="desktop")
        self.write("turn_context", "c", model="gpt-test", turn_id="c")
        self.assertEqual(self.tracker.poll()["requested"], "gpt-test")
        self.write("token_usage_record", model="gpt-6.2-astra", turn_id="a")
        self.assertEqual(self.tracker.poll()["requested"], "gpt-6.3-astra")

    def test_unfinished(self):
        self.first()
        with (self.folder / "a.jsonl").open("a") as out:
            out.write('{"type":"turn_context"')
        self.assertEqual(self.tracker.poll()["requested"], "gpt-6.3-astra")
        with (self.folder / "a.jsonl").open("a") as out:
            out.write(
                ',"timestamp":"2026-12-30T07:05:05Z","payload":{"turn_id":"d","model":"gpt-new"}}\n'
            )
        self.assertEqual(self.tracker.poll()["requested"], "gpt-new")


if __name__ == "__main__":
    unittest.main()
