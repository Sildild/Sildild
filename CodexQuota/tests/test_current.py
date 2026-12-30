import sys, re, unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))


class TestCurrent(unittest.TestCase):
    def setUp(self):
        import probe

        self.p = probe
        self.current = dict(key="K", model="gpt-6.3-astra", safe=True, busy=False)
        self.stop = Mock()
        self.stop.is_set.return_value = False
        self.stop.wait.return_value = False
        self.ops = []
        self.choices = [300, 301, 302]

    def bridge(self, op, h, **args):
        self.assertEqual(h, 55)
        self.assertEqual(args["key"], "K")
        self.ops.append(op)
        if op == "peek":
            return self.current
        if op == "send":
            self.tag = re.search("Q[A-F0-9]{12}", args["message"])[0]
            return dict(self.current, sent=True)
        if op == "read":
            self.assertEqual(self.tag, args["tag"])
            block = (
                "".join(
                    self.tag + k + ":" + ("27, " * n) + "\n" for k, n in zip("ABC", self.choices)
                )
                + self.tag
                + "END"
            )
            return dict(self.current, answer=block)

    def score(self, items):
        if not items:
            return [dict(expected_count=n) for n in self.choices]
        self.assertEqual([len(i["text"].split(",")) for i in items], self.choices)
        return dict(valid=3, top=[dict(model="test")], count=90)

    def simulate(self, bridge=None):
        return self.p.run(
            bridge or self.bridge, 55, self.current, lambda _: None, self.stop, self.score
        )

    def test_one_message(self):
        result = self.simulate()
        self.assertEqual(self.ops, ["peek", "send", "read"])
        self.assertEqual(result["session"], "K")

    def test_hour_boundary(self):
        result = self.simulate()

        def status(age):
            return self.p.status({"K": result}, self.current, result["time"] + age)[1]

        self.assertEqual(status(3599), "一小时内检测过")
        self.assertEqual(status(3600), "已超过一小时")
        self.current.update(key="Z")
        self.assertEqual(status(60), "未检测")
        self.current.update(key="K", model="gpt-other")
        self.assertEqual(status(30), "当前模型未测")

    def test_draft(self):
        self.current["safe"] = False
        with self.assertRaises(self.p.Unavailable):
            self.simulate()
        self.assertEqual(self.ops, ["peek"])

    def test_busy(self):
        self.current["busy"] = True
        with self.assertRaises(self.p.Unavailable):
            self.simulate()
        self.assertEqual(self.ops, ["peek"])

    def test_switch(self):
        def change(op, h, **k):
            return dict(self.bridge(op, h, **k), key="B")

        with self.assertRaises(self.p.Unavailable):
            self.simulate(change)
        self.assertEqual(self.ops, ["peek"])

    def test_no_resend(self):
        def change(op, h, **k):
            v = self.bridge(op, h, **k)
            return dict(v, key="B") if op == "read" else v

        with self.assertRaises(self.p.Unavailable):
            self.simulate(change)
        self.assertEqual(self.ops, ["peek", "send", "read"])

    def test_invalid(self):
        with self.assertRaises(self.p.Unavailable):
            self.p.parse_answer("hello", "Q1", self.choices)

    def test_closed(self):
        self.stop.is_set.return_value = True
        with self.assertRaises(self.p.Unavailable):
            self.simulate()
        self.assertEqual(self.ops, [])
