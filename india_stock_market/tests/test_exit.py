"""trader-in-exit tests. Bars for the ATR stop reuse tests/fixtures/trader-in-entry/
(RELIANCE.NS's real 2026-10-19 five-minute bars, see test_entry.py for where they came from).
The cost figures in Costs are checked against a hand calculation (see test_costs_by_hand)."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from decimal import Decimal

from _load import load, FIX, ROOT

exitp = load("trader-in-exit", "exit")
entry = load("trader-in-entry", "entry")

REL = os.path.join(FIX, "trader-in-entry", "RELIANCE-2026-10-19-5m.json")

# trader-in/plan.json for RELIANCE on 2026-10-19 (entry 9:50 AM, 1R), the contract part
REEL_PLAN = {"created_by": "trader-in-exit", "symbol": "RELIANCE", "exchange": "NSE", "side": "buy",
             "date": "2026-10-19", "setup": "orb",
             "entry": 1227.8, "entry_time": "9:50 AM", "entry_bar": 6, "interval": "5m",
             "opening_range": {"high": 1223.4, "low": 1207.3, "minutes": 15},
             "stop": 1215.35, "stop_rule": "or_mid", "stop_label": "opening-range midpoint",
             "target": 1240.25, "target_r": 1.0, "target_label": "1R (one times the risk)",
             "risk_per_share": 12.45, "reward_risk": 1.0, "flat_by": "15:10", "tick": 0.05, "product": "MIS"}
REEL_ENTRY = {"created_by": "trader-in-entry", "symbol": "RELIANCE", "yahoo_symbol": "RELIANCE.NS", "exchange": "NSE",
              "setup": "orb", "side": "buy", "date": "2026-10-19",
              "status": "triggered", "time": "9:50 AM", "bar_start": "09:45", "bar_index": 6, "price": 1227.8,
              "level": 1223.4, "interval": "5m", "opening_range": {"high": 1223.4, "low": 1207.3, "minutes": 15},
              "source": "yahoo", "checked_at": "2026-10-19T04:22:00Z"}


def run(mod, argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = mod.main(argv)
    return code, out.getvalue(), err.getvalue()


def c(entry_px, stop, target="2R", oh=1223.40, ol=1207.30, atr=None, n=None):
    sr, sp = exitp.parse_stop(stop)
    tr, tp = exitp.parse_target(target)
    return exitp.compute(entry_px, sr, sp, tr, tp, oh, ol, atr, n)


class Math(unittest.TestCase):
    def test_the_reliance_or_mid_1r(self):
        p = c(1227.80, "or-mid", "1R")
        self.assertEqual(p["stop"], Decimal("1215.35"))          # (1223.40 + 1207.30) / 2, exactly on the tick
        self.assertEqual(p["risk"], Decimal("12.45"))
        self.assertEqual(p["target"], Decimal("1240.25"))
        self.assertEqual(p["reward_risk"], Decimal("1.00"))
        self.assertEqual(p["target_label"], "1R (one times the risk)")
        self.assertNotIn("rounded down", p["stop_detail"])
        self.assertIn("Rs 1,223.40 + Rs 1,207.30", p["stop_detail"])

    def test_the_default_2r(self):
        p = c(1227.80, "or-mid")
        self.assertEqual(p["target"], Decimal("1252.70"))
        self.assertEqual(p["target_label"], "2R (two times the risk)")

    def test_stops_round_down_to_the_tick_and_targets_half_up(self):
        p = c(1227.80, "price:1215.329", "1R")
        self.assertEqual(p["stop"], Decimal("1215.30"))             # away from the entry
        self.assertIn("rounded down to the tick", p["stop_detail"])
        p = c(1227.80, "price:1215.30")
        self.assertEqual(p["stop"], Decimal("1215.30"))
        p = c(100, "price:99.15", "1.5R", None, None)               # 100 + 1.5 x 0.85 = 101.275: half up to 101.30
        self.assertEqual(p["target"], Decimal("101.30"))
        self.assertEqual(p["target_label"], "1.5R (1.5 times the risk)")
        p = c(1227.80, "or-mid", "price:1250")
        self.assertEqual(p["reward_risk"], Decimal("1.78"))
        self.assertEqual(p["target_label"], "your price (1.78R)")
        self.assertEqual(p["target_r"], Decimal("1.78"))
        self.assertEqual(c(1227.80, "or-mid", "price:1250.02")["target"], Decimal("1250.00"))

    def test_the_entry_and_the_range_snap_to_the_tick(self):
        p = c(1227.800048828125, "or-mid", "1R", 1223.4000244140625, 1207.300048828125)
        self.assertEqual((p["entry"], p["stop"], p["target"]), (Decimal("1227.80"), Decimal("1215.35"), Decimal("1240.25")))
        self.assertEqual(c(1227.83, "or-low")["entry"], Decimal("1227.85"))

    def test_other_stops(self):
        p = c(1227.80, "or-low")
        self.assertEqual((p["stop"], p["risk"], p["target"]), (Decimal("1207.30"), Decimal("20.50"), Decimal("1268.80")))
        p = c(1227.80, "pct:1")
        self.assertEqual((p["stop"], p["risk"], p["target"]), (Decimal("1215.50"), Decimal("12.30"), Decimal("1252.40")))
        p = c(1227.80, "atr:1.5", atr=7.4572, n=7)
        self.assertEqual(p["stop"], Decimal("1216.60"))             # 1227.80 - 11.1858 = 1216.6142
        self.assertEqual(p["stop_label"], "1.5 x ATR(7) under the entry")
        self.assertIn("fewer than 14", p["stop_detail"])

    def test_a_different_tick(self):
        p = exitp.compute(100, "price", Decimal("99.014"), "r", Decimal("1"), tick=Decimal("0.01"))
        self.assertEqual((p["stop"], p["target"]), (Decimal("99.01"), Decimal("100.99")))

    def test_refusals_say_why(self):
        cases = [("price:1227.80", "2R", "at or above the entry"),
                 ("price:1230", "2R", "at or above the entry"),
                 ("or-mid", "price:1227", "at or below the entry"),
                 ("price:1227.75", "2R", "too tight to survive the spread"),
                 ("pct:0.04", "2R", "too tight to survive the spread")]
        for stop, target, why in cases:
            with self.assertRaises(exitp.PlanError) as cm:
                c(1227.80, stop, target)
            self.assertIn(why, str(cm.exception), stop)
        # 0.05% of 1227.80 is 0.614: a Rs 0.65 risk is allowed, Rs 0.60 is not
        self.assertEqual(c(1227.80, "price:1227.15")["risk"], Decimal("0.65"))
        with self.assertRaises(exitp.PlanError):
            c(1227.80, "price:1227.20")
        with self.assertRaises(exitp.PlanError):
            c(1210.00, "or-mid")                                    # the midpoint is above this entry
        for bad in ("mid-ish", "pct:100", "price:0", "atr:-1"):
            with self.assertRaises(exitp.PlanError):
                exitp.parse_stop(bad)
        for bad in ("0R", "R", "lots", "price:x"):
            with self.assertRaises(exitp.PlanError):
                exitp.parse_target(bad)
        with self.assertRaises(exitp.PlanError):
            c(1227.80, "or-mid", oh=None, ol=None)
        with self.assertRaises(exitp.PlanError):
            c(1227.80, "or-mid", oh=1207.30, ol=1223.40)
        self.assertEqual(exitp.parse_stop("price:Rs 1,215.35"), ("price", Decimal("1215.35")))

    def test_indian_grouping_in_money(self):
        self.assertEqual(exitp.money(Decimal("1215.35")), "Rs 1,215.35")
        self.assertEqual(exitp.money(1234567.5), "Rs 12,34,567.50")
        self.assertEqual(exitp.money(Decimal("99.1")), "Rs 99.10")
        self.assertEqual(exitp.money(Decimal("-12.5")), "Rs -12.50")

    def test_atr_on_the_session_bars(self):
        ch = exitp.load_chart("RELIANCE", "5m", None, REL)
        day = exitp.datetime.date(2026, 10, 19)
        bars = exitp.session_bars(ch, day, "5m", upto_slot=6)
        self.assertEqual(len(bars), 7)                              # 09:15 ... the 09:45 entry bar
        # by hand: the true range of each bar, the first one without the overnight gap
        trs, prev = [], None
        for b in bars:
            r = b["h"] - b["l"]
            if prev is not None:
                r = max(r, abs(b["h"] - prev), abs(b["l"] - prev))
            trs.append(r)
            prev = b["c"]
        self.assertAlmostEqual(trs[0], 1223.4 - 1211.9, places=4)
        atr, n = exitp.atr_of(bars)
        self.assertEqual(n, 7)
        self.assertAlmostEqual(atr, sum(trs) / 7, places=9)
        self.assertAlmostEqual(atr, 7.4572, places=4)
        # later in the day it uses the last 14 bars; the null 15:20 bar never counts
        all_bars = exitp.session_bars(ch, day, "5m")
        self.assertEqual(len(all_bars), 73)
        self.assertEqual(exitp.atr_of(all_bars)[1], 14)


class Costs(unittest.TestCase):
    def test_costs_by_hand(self):
        # Rs 10,000 bought and Rs 10,000 sold: brokerage 0.03% = 3.00 an order (under the Rs 20 cap) = 6.00;
        # STT 0.025% of the sell = 2.50; exchange 0.00297% of 20,000 = 0.594; SEBI Re 0.02;
        # GST 18% of (6 + 0.594 + 0.02) = 1.19; stamp 0.003% of the buy = 0.30
        t = exitp.trade_costs(10000, 10000)
        self.assertEqual((t["brokerage"], t["stt"], t["transaction"], t["sebi"], t["gst"], t["stamp"]),
                         (6.0, 2.5, 0.59, 0.02, 1.19, 0.3))
        self.assertEqual(t["total"], 10.6)
        # Rs 10 lakh each way: the Rs 20 cap binds: 40 + 250 + 59.4 (0.00297% of 20 lakh) + 2 + 18.25 (18% of 101.4) + 30
        t = exitp.trade_costs(1000000, 1000000)
        self.assertEqual((t["brokerage"], t["stt"], t["transaction"], t["sebi"], t["gst"], t["stamp"], t["total"]),
                         (40.0, 250.0, 59.4, 2.0, 18.25, 30.0, 399.65))

    def test_config_rates_are_used(self):
        t = exitp.trade_costs(10000, 10000, {"brokerage_flat": 0, "brokerage_pct": 0})
        self.assertEqual(t["brokerage"], 0.0)
        self.assertEqual(t["stt"], 2.5)

    def test_the_net_r_is_lower_than_the_gross_r(self):
        p = c(1227.80, "or-mid", "1R")
        cp = exitp.cost_plan(p, 8)
        self.assertEqual((cp["gross_risk"], cp["gross_reward"]), (99.6, 99.6))
        self.assertEqual((cp["costs_at_stop"]["total"], cp["costs_at_target"]["total"]), (10.34, 10.48))
        self.assertEqual((cp["net_risk"], cp["net_reward"]), (109.94, 89.12))
        self.assertEqual(cp["net_reward_risk"], 0.81)
        self.assertEqual(cp["break_even"], 1229.15)
        # the break-even is the first tick whose gain covers its own round-trip costs
        e, be = 1227.80, cp["break_even"]
        self.assertGreaterEqual((be - e) * 8, exitp.trade_costs(e * 8, be * 8)["total"])
        self.assertLess((be - 0.05 - e) * 8, exitp.trade_costs(e * 8, (be - 0.05) * 8)["total"])
        # more shares: the Rs 20 cap spreads the brokerage thinner, so the gap narrows
        self.assertGreater(exitp.cost_plan(p, 400)["net_reward_risk"], cp["net_reward_risk"])


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.d)
        os.mkdir("trader-in")

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)

    def write(self, path, doc):
        with open(path, "w") as fh:
            json.dump(doc, fh)

    def plan(self, *args):
        return run(exitp, ["plan", "--now", "2026-10-19 09:53"] + list(args))

    def read_plan(self):
        with open(os.path.join("trader-in", "plan.json")) as fh:
            return json.load(fh)

    def test_entry_to_plan_end_to_end(self):
        code, _, _ = run(entry, ["check", "RELIANCE", "--offline", REL, "--now", "2026-10-19 09:52", "--write"])
        self.assertEqual(code, 0)
        code, text, err = self.plan("--stop", "or-mid", "--target", "1R", "--qty", "8", "--write")
        self.assertEqual(code, 0, err)
        p = self.read_plan()
        for k, v in REEL_PLAN.items():
            self.assertEqual(p[k], v, k)
        self.assertEqual(p["net_reward_risk"], 0.81)
        self.assertEqual(p["costs"]["qty"], 8)
        self.assertEqual(p["costs"]["qty_basis"], "flag")
        self.assertEqual(p["costs"]["net_risk"], 109.94)
        self.assertIn("Stop          Rs 1,215.35  opening-range midpoint", text)
        self.assertIn("Target        Rs 1,240.25  1R (one times the risk)", text)
        self.assertIn("Risk a share  Rs 12.45 (1.01% of the entry)", text)
        self.assertIn("Reward:risk   1.0 gross, 0.81 net of costs (8 shares)", text)
        self.assertIn("Net risk      Rs 109.94 = Rs 99.60 at the stop + Rs 10.34 costs", text)
        self.assertIn("Net reward    Rs 89.12 = Rs 99.60 at the target - Rs 10.48 costs", text)
        self.assertIn("break-even Rs 1,229.15", text)
        self.assertIn("Flat by       15:10 IST", text)
        self.assertIn("not a guarantee", text)
        self.assertIn("contract note", text)
        self.assertIn("/trader-in-timemachine", text)
        self.assertNotIn("pro" + "fit", text.lower())   # never on screen
        code, text, _ = self.plan("--write")                       # the defaults: or-mid, 2R, reference size
        self.assertEqual(self.read_plan()["target"], 1252.70)
        self.assertEqual(self.read_plan()["target_r"], 2.0)
        self.assertEqual(self.read_plan()["costs"]["qty"], 100)
        self.assertEqual(self.read_plan()["costs"]["qty_basis"], "reference")
        self.assertIn("reference size of 100 shares", text)
        code, text, _ = run(exitp, ["show", "--now", "2026-10-19 10:20"])
        self.assertEqual(code, 0)
        self.assertIn("Rs 1,252.70", text)
        self.assertNotIn("not today", text)
        code, text, _ = run(exitp, ["show", "--now", "2026-10-21 10:20"])
        self.assertIn("not today", text)

    def test_manual_flags_and_json(self):
        code, text, _ = self.plan("--symbol", "reliance", "--entry", "1227.80", "--or-high", "1223.40",
                                  "--or-low", "1207.30", "--time", "9:50", "--entry-bar", "6", "--date", "2026-10-19",
                                  "--target", "1R", "--qty", "8", "--json")
        self.assertEqual(code, 0)
        p = json.loads(text)
        for k, v in REEL_PLAN.items():
            self.assertEqual(p[k], v, k)
        self.assertEqual(p["warnings"], ["Net of costs the reward:risk is 0.81, under 1: costs eat a lot of this "
                                         "trade at 8 shares."])

    def test_qty_from_the_config_max_loss(self):
        self.write(os.path.join("trader-in", "entry.json"), REEL_ENTRY)
        self.write(os.path.join("trader-in", "config.json"), {"max_loss_per_trade_inr": 1000})
        code, text, _ = self.plan("--json")
        p = json.loads(text)
        self.assertEqual((p["costs"]["qty"], p["costs"]["qty_basis"]), (80, "max_loss_per_trade_inr"))   # floor(1000 / 12.45)
        self.write(os.path.join("trader-in", "config.json"), {"brokerage_flat": 0, "brokerage_pct": 0, "qty": 10})
        code, text, _ = self.plan("--json")
        p = json.loads(text)
        self.assertEqual(p["costs"]["qty"], 10)
        self.assertEqual(p["costs"]["costs_at_stop"]["brokerage"], 0.0)

    def test_atr_stop_reads_bars(self):
        self.write(os.path.join("trader-in", "entry.json"), REEL_ENTRY)
        code, text, err = self.plan("--stop", "atr:1.5", "--offline", REL, "--json", "--qty", "10")
        self.assertEqual(code, 0, err)
        p = json.loads(text)
        self.assertEqual((p["stop"], p["risk_per_share"], p["target"]), (1216.6, 11.2, 1250.2))
        self.assertEqual((p["stop_rule"], p["atr_bars"]), ("atr", 7))
        self.assertAlmostEqual(p["atr"], 7.4572, places=4)
        code, _, err = self.plan("--stop", "atr:1.5", "--offline", REL, "--entry-bar", "1")
        self.assertEqual(code, 1)
        self.assertIn("at least 3 closed", err)

    def test_refusals_from_the_cli(self):
        self.write(os.path.join("trader-in", "entry.json"), dict(REEL_ENTRY, status="waiting", time=None, price=None,
                                                                  bar_index=None, bar_start=None))
        code, _, err = self.plan()
        self.assertEqual(code, 1)
        self.assertIn("RELIANCE is waiting, not triggered", err)
        code, text, _ = self.plan("--entry", "1223.45", "--json")    # plan ahead at the level
        self.assertEqual(code, 0)
        p = json.loads(text)
        self.assertEqual((p["entry"], p["stop"], p["entry_time"]), (1223.45, 1215.35, None))

        self.write(os.path.join("trader-in", "entry.json"), dict(REEL_ENTRY, setup="level", level=1220.0))
        code, _, err = self.plan()
        self.assertIn("level setup has no opening-range stop", err)
        self.assertEqual(self.plan("--stop", "pct:1")[0], 0)

        code, _, err = self.plan("--side", "sell")
        self.assertIn("longs only", err)
        self.write(os.path.join("trader-in", "entry.json"), dict(REEL_ENTRY, side="sell"))
        code, _, err = self.plan()
        self.assertIn("longs only", err)
        code, _, err = self.plan("--stop", "price:1227.70")
        self.assertIn("longs only", err)
        os.remove(os.path.join("trader-in", "entry.json"))
        code, _, err = self.plan()
        self.assertIn("no entry", err)
        code, _, err = self.plan("--symbol", "RELIANCE")
        self.assertIn("needs --entry", err)
        code, _, err = self.plan("--symbol", "RELIANCE", "--from", "x.json", "--entry", "1")
        self.assertIn("not both", err)
        code, _, err = self.plan("--symbol", "RELIANCE", "--entry", "1227.80", "--or-high", "1223.40")
        self.assertIn("both --or-high and --or-low", err)
        code, _, err = self.plan("--symbol", "RELIANCE", "--entry", "1227.80", "--or-high", "1223.40", "--or-low",
                                 "1207.30", "--qty", "0")
        self.assertIn("--qty must be", err)
        self.assertNotIn("Traceback", err)

    def test_flat_by_config_square_off_and_late_entries(self):
        self.write(os.path.join("trader-in", "entry.json"), REEL_ENTRY)
        self.write(os.path.join("trader-in", "config.json"), {"flat_by": "15:00", "min_reward_risk": 1.5})
        code, text, _ = self.plan("--target", "1R", "--json", "--qty", "8")
        p = json.loads(text)
        self.assertEqual(p["flat_by"], "15:00")
        self.assertIn("under your min_reward_risk 1.5", p["warnings"][0])
        self.write(os.path.join("trader-in", "config.json"), {"flat_by": "15:20"})
        code, text, _ = self.plan("--json")
        p = json.loads(text)
        self.assertEqual(p["flat_by"], "15:20")
        self.assertIn("square off", " ".join(p["warnings"]))
        os.remove(os.path.join("trader-in", "config.json"))

        code, _, err = self.plan("--flat-by", "15:30")
        self.assertEqual(code, 1)
        self.assertIn("at or after the 3:30 PM close", err)
        self.assertEqual(self.plan("--flat-by", "14:00")[0], 0)
        self.write(os.path.join("trader-in", "entry.json"), dict(REEL_ENTRY, time="3:11 PM"))
        code, _, err = self.plan()
        self.assertEqual(code, 1)
        self.assertIn("no time left to hold it", err)

    def test_a_holiday_is_flagged(self):
        self.write(os.path.join("trader-in", "entry.json"), dict(REEL_ENTRY, date="2026-10-20"))
        code, text, _ = run(exitp, ["plan", "--now", "2026-10-20 09:53", "--json", "--qty", "8"])
        self.assertEqual(code, 0)
        self.assertIn("The NSE is closed on 2026-10-20 (Dussehra)", json.loads(text)["warnings"][0])

    def test_show_without_a_plan(self):
        code, text, _ = run(exitp, ["show"])
        self.assertEqual(code, 1)
        self.assertIn("No plan", text)


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(ROOT, "trader-in-exit", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("---\nname: trader-in-exit\n"))
        self.assertGreater(len(text.splitlines()), 60)
        safety = text[text.index("## Safety"):]            # the pack's shared safety block
        for must in ("not financial advice", "Paper trading by default", "Always allow", "never in the chat"):
            self.assertIn(must, safety)
        low = " ".join(text.lower().split())
        for must in ("before the entry", "a stop is a plan, not a guarantee", "day trading loses most people money",
                     "/trader-in-timemachine", "/trader-in-budget", "longs only", "rs 1,215.35", "rs 1,240.25",
                     "rs 12.45", "1,252.70", "too tight to survive the spread", "net of costs", "0.05", "15:10",
                     "contract note"):
            self.assertIn(must, low)
        for never in ("\u2014", "tick " + "by tick", "real " + "time", "pro" + "fit", "nyse", "new york"):
            self.assertNotIn(never, low)


if __name__ == "__main__":
    unittest.main()
