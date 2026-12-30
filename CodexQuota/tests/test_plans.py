import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

here = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(here / "app"))
before = os.getcwd()
tmp = tempfile.TemporaryDirectory()
os.environ["LOCALAPPDATA"] = tmp.name
os.environ["CODEX_HOME"] = str(Path(tmp.name) / "codex")
import monitor
import plans
from plans import (
    Config,
    calculate,
    explicit_multiplier,
    load_config,
    save_config,
    snapshot,
    turn_summary,
)
from turn_usage import percent_text

os.chdir(before)


def tearDownModule():
    tmp.cleanup()


class PlanTests(unittest.TestCase):
    def setUp(self):
        root = Path(tmp.name) / self._testMethodName
        root.mkdir()
        self.plan_file = root / "plan-settings.json"
        for obj, name, value in (
            (monitor, "base", root),
            (monitor, "root", root / "home"),
            (plans, "SETTINGS", self.plan_file),
        ):
            p = patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.db = monitor.db()
        self.addCleanup(self.db.close)
        self.now = 1_800_000_000
        self.reset = self.now + 86400

    def log(self, offset, plan, used, delta=0, reset=None):
        t = self.now + offset
        with self.db as c:
            c.execute("INSERT INTO limits VALUES(?,?,?,?)", (t, plan, reset or self.reset, used))
            if delta:
                c.execute(
                    "INSERT INTO usage VALUES(?,?,?,?,?,?,?)", (t, "test", "test", delta, 0, 0, 0)
                )

    def plus(self):
        self.log(-400, "plus", 3, 300)
        for k in range(1,26):
            self.log(-350+10*k, "plus", 3+k, 800_000)
        return snapshot(self.db, self.now)

    def test_reference_ratio(self):
        s = self.plus()
        self.assertIsNone(calculate(s, Config())["ratio"])
        for n in (0, 1, 10, 20, 2.5):
            r = calculate(s, Config(n, 80_000_000, reference=1_000_000_000))
            self.assertAlmostEqual(r["observedRatio"], 0.08)
            self.assertAlmostEqual(r["ratio"], 0.08 * (n or 1))
            self.assertEqual(r["ratioSimulated"], bool(n))
            self.assertEqual(r["displayPercent"], 72)
        for change in (dict(live=False), dict(points=0), dict(drop=3)):
            self.assertIsNone(calculate(dict(s, **change), Config(reference=10_000))["ratio"])

    def test_repeats_and_jump(self):
        self.log(-1800, "prolite", 0)
        self.log(-1400, "prolite", 6, 15_000_000)
        cfg = Config(reference=1_000_000_000)
        before = calculate(snapshot(self.db, self.now), cfg)
        self.log(-1300, "prolite", 6, 4_000_000)
        after = calculate(snapshot(self.db, self.now), cfg)
        self.assertEqual(after["ratio"], before["ratio"])
        self.assertIsNone(after["ratio"])
        self.assertEqual(after["week"],cfg.reference)
        self.assertEqual(after["percent"],before["percent"])
        self.assertEqual(after["calibrationTokens"], 15_000_000)
        self.assertEqual(after["observed"], 19_000_000)
        self.log(-100, "prolite", 8, 100_000)
        nxt = calculate(snapshot(self.db, self.now), cfg)
        self.assertTrue(nxt["gapWarning"])
        self.assertEqual(nxt["gapCount"], 2)
        self.assertIsNone(nxt["ratio"])
        self.assertEqual(nxt["cleanPoints"],0)
        self.assertEqual(nxt["observedLabel"], "等待有效样本")

    def test_reference_from_two_earliest_clean_periods(self):
        for i,(span,amount) in enumerate([(80,800_000),(25,999_000),(60,460_000),(90,1_900_000)]):
            t=-20000+i*3500
            self.log(t, "pro", 0, reset=self.now+t+2000)
            self.log(t+100, "pro", span, amount, reset=self.now+t+2000)
        self.log(-1000, "pro", 25)
        self.log(-950, "pro", 45, 360_000)
        s = snapshot(self.db, self.now)
        r = calculate(s, Config())
        self.assertEqual(r["referenceWeek"], 900_000)
        self.assertEqual(r["referenceCount"], 2)
        self.assertEqual(r["ratio"], 2)
        self.assertEqual(r["observedLabel"], "约双倍")
        self.assertFalse(r["ratioEarly"])
        self.assertEqual(calculate(s, Config(reference=3_600_000))["observedLabel"], "约一半")
        self.assertEqual(calculate(s, Config(reference=1_800_000))["observedLabel"], "接近基准")

    def test_reset_same_id_recovers_and_config_survives(self):
        cfg=Config(reference=100_000)
        save_config(cfg.choose(10))
        self.assertEqual(load_config().choose(0), cfg)
        for bad in (-1, True, 1.5, 10**13):
            with self.assertRaises(ValueError):
                Config(reference=bad)
        self.log(-300, "plus", 60)
        self.log(-200, "plus", 0, 900_000)
        self.log(-100, "plus", 10, 5_000)
        r = calculate(snapshot(self.db, self.now), cfg)
        self.assertEqual(r["ratio"], .5)
        self.assertEqual(r["points"], 10)
        self.assertEqual(r["observed"], 5_000)
        self.assertIsNone(calculate(snapshot(self.db, self.reset), cfg)["ratio"])
        self.log(-90, "plus", 0, 2_000, reset=self.reset+100000)
        self.assertIsNone(calculate(snapshot(self.db, self.now), cfg)["ratio"])

    def test_later_tokens_without_a_weekly_snapshot(self):
        s = self.plus()
        with self.db as c:
            c.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?)", (self.now-10, "test", "test", 80_000, 0, 0, 0))
        nxt = snapshot(self.db, self.now)
        self.assertEqual(nxt["observed"], 20_080_000)
        self.assertEqual(nxt["displayPercent"], 71.9)
        self.assertEqual(nxt["projection"], s["projection"])
        self.assertEqual(nxt["calibrationTime"], s["calibrationTime"])

    def test_zero_boundary_includes_first_record(self):
        self.log(-1500, "prolite", 0, 500)
        self.log(-1400, "prolite", 5, 1500)
        r = snapshot(self.db, self.now)
        self.assertEqual(r["observed"], 2000)
        self.assertEqual(r["calibrationTokens"], 2000)
        self.assertEqual(r["projection"], 40000)

    def test_compaction_and_partial_log(self):
        import io
        from turn_usage import turn_tokens
        folder=monitor.root/"sessions"
        folder.mkdir(parents=True)
        f=folder/"sample.jsonl"
        def row(kind,n,**values):
            t=dt.datetime.fromtimestamp(self.now+n, dt.timezone.utc).isoformat()
            return json.dumps(dict(type=kind,timestamp=t,payload=values))+"\n"
        def use(v):
            return dict(input_tokens=v,cached_input_tokens=v//2,output_tokens=10,reasoning_output_tokens=2,total_tokens=v+10)
        def raw(rid, n, v):
            return row("token_usage_record", n, response_id=rid, model="m",usage=use(v))
        def event(n,v):
            return row("event_msg",n,type="token_count",info=dict(total_token_usage=use(v),last_token_usage=use(v)))
        def check(n):
            monitor.scan()
            monitor.scan()
            self.assertEqual(self.db.execute("SELECT sum(inp+out) FROM usage").fetchone()[0],n)
        section=row("event_msg",-10,type="task_started",turn_id="x")+raw("a",-9,100)
        f.write_text(section)
        check(110)
        section+=event(-8,100)+raw("b",-7,300)+row("compacted",-6)+event(-5,100)+raw("b",-7,300)
        f.write_text(section)
        check(420)
        blob=section.encode()
        self.assertEqual(turn_tokens(io.BytesIO(blob),len(blob),"x"),420)
        with self.db as c:
            c.execute("DELETE FROM audit_pos")
        check(420)

    def test_tool_latency_and_cache_split(self):
        values=(900,700,100,40)
        with self.db as c:
            monitor.ingest_delta(c,"x",self.now-80,"m",values)
            monitor.reconcile(c,"x",[("first",self.now-780,"m",values)])
            monitor.reconcile(c,"x",[("second",self.now-60,"m",values)])
            monitor.ingest_delta(c,"x",self.now-1,"m",values)
        self.log(-1200,"prolite",0)
        self.log(-1,"prolite",5)
        s=snapshot(self.db,self.now)
        self.assertEqual(s["observed"],2000)
        self.assertEqual(s["observedFresh"],400)
        self.assertEqual(s["observedCached"],1400)
        self.assertEqual(s["observedOutput"],200)
        self.assertEqual(s["observedReason"],80)
        self.assertEqual(c.execute("SELECT sum(single) FROM usage_match").fetchone()[0],0)

    def test_two_separate_equal_responses(self):
        values=(1000,200,50,10)
        with self.db as c:
            monitor.ingest_delta(c,"a",100,"m",values)
            monitor.ingest_delta(c,"a",104,"m",values)
            rows=[("a",99.9,"m",values), ("b",103.9,"m",values)]
            monitor.reconcile(c,"a",rows)
            monitor.reconcile(c,"a",rows)
            self.assertEqual(c.execute("SELECT count(*) FROM usage").fetchone()[0],2)

    def test_interval_not_false_precision(self):
        self.plus()
        self.log(-50, "plus", 28, 1_000_000)
        s = calculate(snapshot(self.db,self.now),Config(reference=80_000_000))
        self.assertEqual(plans.percent_label(s),"≈71–72%")
        self.assertEqual(plans.amount_range(s),"5680.0–5760.0万")
        self.assertEqual(s["ratio"],1)
        self.assertEqual(s["grossRatio"],1.05)
        self.assertEqual(s["percent"],72)
        self.log(-5,"plus",29)
        same=calculate(snapshot(self.db,self.now), Config(reference=80_000_000))
        self.assertIsNone(same["estimateUpper"])
        self.assertEqual(plans.percent_label(same),"71.000%")

    def test_switch(self):
        s = self.plus()
        for n in (1, 5, 10, 20, 50, 2.5):
            with self.subTest(n=n):
                r = calculate(s, Config().choose(n))
                self.assertEqual(
                    (r["percent"], r["displayPercent"], r["reset"]), (72, 72, self.reset)
                )
                self.assertEqual(r["week"], 80_000_000 * n)
                self.assertEqual(r["estimate"], 57_600_000 * n)
                self.assertFalse(r["example"])
        self.assertEqual(self.db.execute("select count(*) from limits").fetchone()[0], 26)
        self.assertEqual(calculate(s, Config())["badge"], "Plus")

    def test_switch_without_log(self):
        s = snapshot(self.db, self.now)
        self.assertIsNone(calculate(s, Config())["week"])
        for n in (1, 10, 20):
            r = calculate(s, Config(n))
            self.assertTrue(r["example"])
            self.assertIsNone(r["estimate"])
            self.assertIsNone(r["percent"])
            self.assertEqual(r["week"], n * plans.EXAMPLE)

    def test_manual_base(self):
        s = self.plus()
        r = calculate(s, Config(20, 120_000_000))
        self.assertEqual(r["week"], 2_400_000_000)
        self.assertEqual(r["estimate"], 1_728_000_000)
        self.assertEqual(calculate(r, Config(10, 120_000_000))["estimate"], 864_000_000)
        self.assertEqual(calculate(r, Config(1, 120_000_000))["estimate"], 86_400_000)

    def test_percent_does_not_follow_multiplier(self):
        s = self.plus()
        self.log(-20, "plus", 28, 80_000)
        repeated = snapshot(self.db, self.now)
        self.assertEqual(s["measured"], repeated["measured"])
        self.assertEqual(repeated["displayPercent"], 71.9)
        for n in (0, 1, 10, 20, 50):
            result = calculate(repeated, Config(n, 123456))
            self.assertEqual(result["displayPercent"], 71.9)
            self.assertEqual(result["percent"], 72)

    def test_expired(self):
        self.plus()
        r = calculate(snapshot(self.db, self.reset), Config(10, 10000))
        self.assertIsNone(r["displayPercent"])
        self.assertIsNone(r["estimate"])
        self.assertFalse(r["live"])
        self.assertEqual(r["week"], 100000)

    def test_raw_and_zero(self):
        self.log(-100, "pro", 1.25)
        self.assertEqual(
            calculate(snapshot(self.db, self.now), Config(10, 1000))["displayPercent"], 98.75
        )
        self.log(-20, "pro", 100)
        self.assertEqual(calculate(snapshot(self.db, self.now), Config(10, 1000))["estimate"], 0)

    def test_historical_plus_only(self):
        self.log(-800000, "plus", 0, reset=self.now - 500000)
        self.log(-700000, "plus", 60, 60_000_000, reset=self.now - 500000)
        self.log(-600000, "pro", 0, reset=self.now - 300000)
        self.log(-400000, "pro", 80, 1_600_000_000, reset=self.now - 300000)
        self.log(-1000, "prolite", 5)
        r = calculate(snapshot(self.db, self.now), Config(10))
        self.assertEqual(r["baseline"], 100_000_000)
        self.assertEqual(r["week"], 1_000_000_000)
        self.assertFalse(r["example"])

    def test_no_silent_pro_mapping(self):
        self.log(-1000, "prolite", 5)
        self.log(-900, "prolite", 30, 240_000_000)
        s = snapshot(self.db, self.now)
        r = calculate(s, Config())
        self.assertEqual(r["week"], 960_000_000)
        self.assertEqual(r["multiplier"], 0)
        self.assertEqual(r["badge"], "ProLite")
        cfg = Config().bind("ProLite", 10)
        linked = calculate(s, cfg)
        self.assertEqual(linked["inferred"], 10)
        self.assertEqual(linked["baseline"], 96_000_000)
        self.assertEqual(calculate(s, cfg.choose(20))["week"], 1_920_000_000)
        self.assertEqual(calculate(s, cfg.choose(1))["week"], 96_000_000)
        self.assertEqual(calculate(s, cfg.bind("prolite", 0))["multiplier"], 0)

    def test_new_plan_and_link(self):
        cfg = Config(0, 90_000_000).bind("pro", 20).bind("ProLite", 10)
        for idx, (log, m) in enumerate(
            [("plus", 1), ("prolite", 10), ("pro", 20), ("pro_max", None)]
        ):
            self.log(-100 + idx, log, 10)
            r = calculate(snapshot(self.db, self.now), cfg)
            self.assertEqual(r["week"], m * 90_000_000 if m else None)

    def test_ambiguous_and_explicit_tiers(self):
        for v in ("pro", "prolite", "promax", "business", "unknown", None, "5-hour"):
            self.assertEqual(explicit_multiplier(v), 0)
        for v, n in [
            ("Plus", 1),
            ("pro_10x", 10),
            ("PRO-20X", 20),
            ("×5", 5),
            ("x50", 50),
            ("Plus ×10", 10),
        ]:
            self.assertEqual(explicit_multiplier(v), n)

    def test_low_sample_and_reset(self):
        self.log(-900, "plus", 8)
        self.log(-800, "plus", 10, 100000)
        r = snapshot(self.db, self.now)
        self.assertTrue(r["early"])
        self.assertIsNone(r["plusSample"])
        self.log(-700, "plus", 0, 1000)
        r = snapshot(self.db, self.now)
        self.assertIsNone(r["measured"])
        self.assertEqual(r["percent"], 100)

    def test_turn(self):
        s = self.plus()
        for n in (1, 5, 10, 20):
            r = turn_summary(self.now, 80000, calculate(s, Config(n)))
            self.assertAlmostEqual(r["tokenShare"], 0.1 / n)
            self.assertNotIn("percent", r)
            self.assertEqual(r["tokens"], 80000)
        self.assertEqual(percent_text(80000, 800_000_000), "0.010%")
        self.assertEqual(percent_text(80000, 1_600_000_000), "0.0050%")
        self.assertIsNone(turn_summary(self.now, 100, calculate({}, Config()))["tokenShare"])

    def test_same_percent_is_not_charge(self):
        from turn_usage import weekly_change, weekly_labels, last_label
        same = weekly_change([(9, self.reset, "pro")] * 3)
        for week in (10000, 1000000, None):
            t = turn_summary(self.now, 571, dict(week=week), same)
            self.assertEqual(last_label(t),"≈" + percent_text(571, week) if week else "待校准")
            self.assertEqual(weekly_labels(t),("9% → 9%","读数未变"))

    def test_weekly_edge_cases(self):
        from turn_usage import weekly_change, weekly_sample
        self.assertIsNone(weekly_sample(dict(rate_limits={"primary":{"window_minutes":300,"used_percent":73,"resets_at":self.reset}})))
        w = {"window_minutes":10080,"used_percent":39,"resets_at":self.reset}
        self.assertIsNone(weekly_sample(dict(rate_limits={"limit_id":"other","secondary":w})))
        self.assertEqual(weekly_sample(dict(rate_limits={"primary":{},"secondary":w}))[0],39)
        first=(9,self.reset,"pro")
        for state, readings in (
            ("single",[first]),("missing",[]),
            ("reset",[first,(0,self.reset+5000,"pro")]),
            ("reset",[first,(10,self.reset,"plus")]),
            ("corrected",[first,(8,self.reset,"pro"),first]),
            ("changed",[first,(10,self.reset,"pro")])):
            self.assertEqual(weekly_change(readings)["state"],state)

    def test_new_toast_recovery_and_boundaries(self):
        from turn_usage import TurnWatcher, recover_weekly, last_label
        home=monitor.root/"sessions"
        home.mkdir(parents=True)
        f=home/"test.jsonl"
        now=dt.datetime.now(dt.timezone.utc)
        def event(name, **p):
            return json.dumps(dict(timestamp=now.isoformat(),type=name,payload=p))+chr(10)
        def snap(pct):
            w=dict(used_percent=pct,window_minutes=10080,resets_at=self.reset)
            return event("event_msg",type="token_count",rate_limits={"primary":w})
        meta=event("session_meta",source="desktop")
        f.write_text(meta+snap(5))
        watcher=TurnWatcher(home)
        turn=event("event_msg",type="task_started",turn_id="t")+snap(8)
        turn+=event("token_usage_record",turn_id="t",response_id="s",usage={"input_tokens":550,"cached_input_tokens":530,"output_tokens":21})
        turn+=snap(9)+event("event_msg",type="task_complete",turn_id="t")
        with f.open("a") as out:out.write(turn)
        stamp,tokens,details=watcher.poll()[0]
        self.assertEqual(tokens,571)
        self.assertEqual(details["cached"],530)
        self.assertEqual(last_label(turn_summary(stamp,tokens,dict(week=10000),details)), "≈5.71%")
        self.assertEqual((details["start"],details["end"]),(8,9))
        self.assertEqual(watcher.poll(),[])
        self.assertEqual(recover_weekly(home,stamp,tokens),details)
        self.assertEqual(recover_weekly(home,stamp,tokens+1)["state"],"missing")

    def test_gap_then_two_continuous_points(self):
        self.log(-700000,"pro",0,reset=self.now-500000)
        self.log(-699900,"pro",80,800_000,reset=self.now-500000)
        self.log(-2500,"pro",0)
        self.log(-1500,"pro",4,50)
        self.log(-1400,"pro",5,3000)
        self.log(-1300,"pro",6,6000)
        self.log(-500,"pro",8,200)
        self.log(-400,"pro",9,4000)
        self.log(-300,"pro",10,12000)
        s=calculate(snapshot(self.db,self.now),Config())
        self.assertEqual((s["cleanPoints"],s["gapCount"]),(2,2))
        self.assertEqual(s["week"],980000)
        self.assertAlmostEqual(s["ratio"],.98)
        self.assertTrue(s["ratioEarly"])
        self.log(-200,"pro",10,1000)
        repeat=calculate(snapshot(self.db,self.now),Config())
        self.assertEqual(s["week"],repeat["week"])
        self.assertLess(repeat["estimate"],s["estimate"])

    def test_response_to_persistent_change_and_outlier(self):
        from week_precision import capacity
        for n in (0.5,1.,2.):
            sample=[(int(10000*n),0,0)]*10
            sample[5]=(300000000,0,0)
            week,weights=capacity(sample,1000000,(1.,1.,1.))
            self.assertEqual(week,round(1000000*n))
            self.assertEqual(weights,(1.,1.,1.))

    def test_inputs_and_outputs_are_weighted_once(self):
        data=dict(week=1_000_000, mixWeights=(.5,2.,3.))
        details=dict(cached=800,output=100)
        t=turn_summary(self.now,1000,data,details)
        self.assertAlmostEqual(t["estimatedPoints"],.09)
        self.assertAlmostEqual(t["tokenShare"],.1)
        self.assertTrue(t["mixAdjusted"])
        for item in (dict(data,manual=True),dict(data,example=True)):
            self.assertAlmostEqual(turn_summary(self.now,1000,item,details)["estimatedPoints"],.1)
        self.assertAlmostEqual(turn_summary(self.now,1000,data)["estimatedPoints"],.1)

    def test_late_or_repeated_ticks_do_not_form_fake_intervals(self):
        from week_precision import intervals
        for i,p in enumerate([0,1,2,1,2,3,4,5]):
            self.log(-900+i*10,"plus",p,100)
        self.log(-100,"plus",6,150)
        parts=intervals(self.db,self.now-1000,self.now,"plus")
        self.assertEqual([sum(r) for r in parts],[100,300,100,100])

    def test_saved_and_corrupt(self):
        cfg = Config(10, 222_222).bind("pro", 20).choose(2.75)
        save_config(cfg)
        self.assertEqual(load_config(), cfg)
        save_config(cfg.choose(0))
        self.assertEqual(load_config().bindings, {"pro": 20})
        self.assertEqual(load_config().custom, 2.75)
        for raw in (
            "not json",
            "[]",
            "null",
            '{"plus": -1}',
            '{"multiplier": "20"}',
            '{"multiplier": NaN}',
            '{"bindings":{"plus":20}}',
        ):
            self.plan_file.write_text(raw)
            self.assertEqual(load_config(), Config())

    def test_validate_input(self):
        for n in (-1, 0.001, 1.111, 1000, True, None, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                Config(n)
        for b in (-1, 1.01, False, 1_000_000_000_001):
            with self.assertRaises(ValueError):
                Config(10, b)

    def test_jsonl(self):
        directory = monitor.root / "sessions"
        directory.mkdir(parents=True)
        path = directory / "demo.jsonl"

        def record(delta, minutes, pct):
            stamp = dt.datetime.fromtimestamp(self.now + delta, dt.timezone.utc).isoformat()
            payload = {
                "type": "token_count",
                "rate_limits": {
                    "plan_type": "plus",
                    "primary": dict(window_minutes=minutes, resets_at=self.reset, used_percent=pct),
                },
            }
            return json.dumps(dict(type="event_msg", timestamp=stamp, payload=payload)) + "\n"

        path.write_text(record(-100, 300, 75))
        monitor.scan()
        self.assertTrue(snapshot(self.db, self.now)["waiting"])
        with path.open("a") as f:
            f.write(record(-50, 10080, 28))
        monitor.scan()
        monitor.scan()
        self.assertEqual(self.db.execute("select count(*) from limits").fetchone()[0], 1)
        self.assertEqual(
            calculate(snapshot(self.db, self.now), Config(20, 1000))["estimate"], 14400
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
