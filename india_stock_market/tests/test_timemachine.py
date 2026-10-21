import gzip
import hashlib
import io
import json
import os
import random
import shutil
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX

tm = load("trader-in-timemachine", "timemachine")

DIR = os.path.join(FIX, "trader-in-timemachine")
# REAL data: Yahoo v8 chart, RELIANCE.NS and TCS.NS, range=60d interval=5m, fetched 2026-10-21 about 16:51 IST
# (after the close). Note Yahoo returned no price for the 15:20 and 15:25 bars of most sessions: the tool copes.
REL = os.path.join(DIR, "RELIANCE-60d5m.json.gz")
TCS = os.path.join(DIR, "TCS-60d5m.json.gz")
with gzip.open(REL, "rt", encoding="utf-8") as _fh:
    TEXT = _fh.read()
NOW = "2026-10-21 16:00"
NOW_UTC = tm.parse_now(NOW)

# A real plan computed from the fixture's own bars on Monday 2026-10-19: opening range (09:15-09:30)
# 1207.30 to 1223.40; the 09:45 bar is the first to close above it (1227.80); stop = range midpoint rounded
# down to the 0.05 tick; target 1R. qty 80 is a size for the cost math.
PLAN = {"created_by": "trader-in-exit", "symbol": "RELIANCE", "side": "buy", "date": "2026-10-19", "setup": "orb",
        "entry": 1227.80, "entry_time": "9:50 AM", "entry_bar": 6, "interval": "5m",
        "opening_range": {"high": 1223.40, "low": 1207.30, "minutes": 15},
        "stop": 1215.35, "stop_rule": "or_mid", "stop_label": "opening-range midpoint",
        "target": 1240.25, "target_r": 1.0, "target_label": "1R (one times the risk)",
        "risk_per_share": 12.45, "reward_risk": 1.0, "flat_by": "15:10", "qty": 80}


def sha(x):
    return hashlib.sha256(json.dumps(x).encode("utf-8")).hexdigest()[:16]


def plan(**kw):
    raw = dict(PLAN)
    raw.update(kw)
    return tm.normalize_plan(raw)


def machine(p=None, text=TEXT, now=NOW_UTC, **kw):
    return tm.time_machine(text, p or plan(), now, **kw)


def edited(fn):
    """The fixture's chart JSON, changed by fn(result), back as text."""
    doc = json.loads(TEXT)
    fn(doc["chart"]["result"][0])
    return json.dumps(doc)


def keep_bars(result, keep):
    """Keep only the bars where keep(ts) is true."""
    q = result["indicators"]["quote"][0]
    idx = [i for i, ts in enumerate(result["timestamp"]) if keep(ts)]
    result["timestamp"] = [result["timestamp"][i] for i in idx]
    for k in q:
        q[k] = [q[k][i] for i in idx]


def ist(ts):
    return tm.to_ist(tm.utc_of(ts))


def stamp(y, mo, d, h, mi):
    """Epoch seconds of an IST wall-clock time."""
    local = tm.datetime.datetime(y, mo, d, h, mi)
    return int((tm.ist_to_utc(local) - tm.EPOCH).total_seconds())


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = tm.main(argv)
    return code, out.getvalue(), err.getvalue()


class Reel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = machine()

    def test_the_odds(self):
        # pinned from this implementation on the real fixture (regression pins, seed 19)
        m = self.doc["mc"]
        self.assertEqual((m["replays"], m["seed"], m["window"], m["until"]), (10000, 19, 2, "15:10"))
        self.assertEqual(m["pool_sessions"], 57)
        self.assertEqual(m["bars_left"], 64)
        self.assertEqual((m["pool_from"], m["pool_to"]), ("2026-07-27", "2026-10-16"))
        self.assertEqual((m["p_target"], m["p_stop"], m["p_neither"], m["p_green"]), (0.1554, 0.167, 0.6776, 0.4806))
        self.assertEqual((m["median_close"], m["p5_close"], m["p95_close"]), (1227.38, 1213.09, 1242.73))
        self.assertEqual((m["avg_R"], m["r_at_target"]), (-0.026, 1.0))
        self.assertAlmostEqual(m["p_target"] + m["p_stop"] + m["p_neither"], 1.0, places=6)

    def test_net_of_costs(self):
        n = self.doc["mc"]["net"]
        self.assertEqual((n["qty"], n["avg_R_net"], n["p_green_net"]), (80, -0.108, 0.4355))
        self.assertEqual((n["cost_at_target"], n["cost_at_stop"]), (82.1, 81.53))
        self.assertEqual((n["r_net_at_target"], n["r_net_at_stop"]), (0.918, -1.082))
        # costs always make a result worse
        self.assertLess(n["avg_R_net"], self.doc["mc"]["avg_R"])
        self.assertLess(n["p_green_net"], self.doc["mc"]["p_green"])

    def test_the_history_replay(self):
        h = self.doc["history"]
        self.assertEqual((h["sessions"], h["triggered"]), (57, 27))
        self.assertEqual((h["target"], h["stop"], h["close"], h["green"]), (13, 11, 3, h["green"]))
        self.assertEqual((h["avg_R"], h["avg_R_net"]), (0.018, -0.227))
        self.assertEqual(h["rule"], {"setup": "orb", "or_minutes": 15, "stop_rule": "or_mid", "target_r": 1.0})
        first = h["trades"][0]
        self.assertEqual((first["date"], first["entry"], first["stop"], first["target"], first["outcome"]),
                         ("2026-07-28", 1277.0, 1273.0, 1281.0, "stop"))
        self.assertLess(first["R_net"], first["R"])
        for t in h["trades"]:     # every price sits on the 0.05 tick
            for k in ("entry", "stop", "target"):
                self.assertAlmostEqual(round(t[k] / 0.05) * 0.05, t[k], places=6, msg=t)

    def test_the_verdict_says_coin_flip(self):
        self.assertEqual(self.doc["verdict"], "Close to a coin flip: target first 15.5 % vs stop first 16.7 %.")
        self.assertEqual(self.doc["verdict_notes"],
                         ["67.8 % of the replays hit neither by 3:10 PM; the price at 3:10 PM decides those."])

    def test_bands_start_at_the_entry(self):
        m = self.doc["mc"]
        self.assertEqual(m["bands"][0], [1227.8] * 5)
        self.assertEqual(len(m["bands"]), 65)
        self.assertEqual((m["band_times"][0], m["band_times"][-1], len(m["band_times"])), ("09:50", "15:10", 65))
        self.assertEqual(len(m["sample_paths"]), 160)
        self.assertTrue(all(p[0] == 1227.8 and len(p) == 65 for p in m["sample_paths"]))

    def test_the_plan_is_carried_through(self):
        p = self.doc["plan"]
        self.assertEqual((p["symbol"], p["exchange"], p["yahoo_symbol"]), ("RELIANCE", "NSE", "RELIANCE.NS"))
        self.assertEqual((p["entry"], p["stop"], p["target"], p["entry_bar"], p["entry_time"]),
                         (1227.8, 1215.35, 1240.25, 6, "9:50 AM"))
        self.assertEqual((p["risk_per_share"], p["target_r"], p["flat_by"], p["qty"]), (12.45, 1.0, "15:10", 80))
        self.assertEqual(self.doc["warnings"], [])
        self.assertEqual(self.doc["created_by"], "trader-in-timemachine")
        self.assertEqual(self.doc["data"]["last_bar"], "2026-10-21 15:15 IST")

    def test_the_text_report(self):
        text = "\n".join(tm.report(self.doc))
        for line in ("RELIANCE buy, Monday 2026-10-19: entry 1227.80 at 9:50 AM (bar 6), stop 1215.35, target 1240.25",
                     "10,000 replays", "64 five-minute bars", "seed 19", "57 full sessions",
                     "target first   15.5 %", "stop first     16.7 %", "neither        67.8 %   still open at 3:10 PM",
                     "median 1227.38, 90 % of replays between 1213.09 and 1242.73", "Average R: -0.026",
                     "After costs (80 shares, NSE intraday): a round trip costs Rs 82.10 at the target",
                     "fired 27 times: 13 target, 11 stop, 3 neither. Average R +0.018 (-0.227 after costs)",
                     "Close to a coin flip", "not a prediction", "--seed 19", "contract note"):
            self.assertIn(line, text)
        for word in ("profit", "P&L", "guarantee", "real time", "tick by tick", "New York", "$"):
            self.assertNotIn(word, text)


class Seeds(unittest.TestCase):
    def test_same_seed_same_numbers(self):
        a = machine(replays=2000, seed=5)["mc"]
        b = machine(replays=2000, seed=5)["mc"]
        self.assertEqual(a, b)

    def test_another_seed_gives_other_numbers(self):
        m = machine(seed=7)["mc"]
        self.assertNotEqual((m["p_target"], m["p_stop"], m["median_close"]), (0.1554, 0.167, 1227.38))
        self.assertAlmostEqual(m["p_target"] + m["p_stop"] + m["p_neither"], 1.0, places=6)

    def test_costs_do_not_touch_the_random_draws(self):
        a = machine(plan(qty=10), replays=1000)["mc"]
        b = machine(plan(qty=500), replays=1000)["mc"]
        for k in ("p_target", "p_stop", "p_neither", "median_close", "bands", "sample_paths", "avg_R"):
            self.assertEqual(a[k], b[k], k)
        self.assertNotEqual(a["net"]["avg_R_net"], b["net"]["avg_R_net"])

    def test_the_draws_are_stable_across_pythons(self):
        r = random.Random(19)
        self.assertEqual([r.randint(-2, 2) for _ in range(8)], [-2, 2, -2, 2, -1, 1, 0, 2])
        self.assertEqual(r.choice(range(59)), 18)

    def test_window_and_replays(self):
        a = machine(replays=500, window=0)["mc"]
        self.assertEqual((a["replays"], a["window"]), (500, 0))
        self.assertNotEqual(a["bands"], machine(replays=500)["mc"]["bands"])
        with self.assertRaises(tm.TMError):
            machine(replays=0)
        with self.assertRaises(tm.TMError):
            machine(window=11)


class Bars(unittest.TestCase):
    def setUp(self):
        self.result = tm.chart_result(TEXT, "RELIANCE.NS")

    def test_ist_session_and_the_empty_closing_bars(self):
        meta, bars, dropped = tm.parse_bars(self.result, NOW_UTC)
        self.assertEqual(dropped["no_price"], 110)            # Yahoo's null 15:15-15:25 bars
        self.assertEqual(dropped["not_complete"], 1)          # the data's own time is 15:29:20, before the 15:30 close
        self.assertEqual(dropped["outside_hours"], 0)
        first = bars[0]
        self.assertEqual((first["date"], first["start"], first["slot"]), ("2026-07-27", "09:15", 0))
        last = bars[-1]
        self.assertEqual((last["date"], last["start"]), ("2026-10-21", "15:15"))
        self.assertEqual(last["slot"], 72)
        entry = [b for b in bars if b["date"] == "2026-10-19" and b["slot"] == 6][0]
        self.assertEqual((entry["start"], round(entry["c"], 2)), ("09:45", 1227.8))
        # a trading day has 75 slots; the pool needs 72
        self.assertEqual((tm.SESSION_BARS, tm.MIN_BARS), (75, 72))

    def test_sessions_with_empty_closing_bars_are_still_used(self):
        days = tm.split_sessions(tm.parse_bars(self.result, NOW_UTC)[1])
        self.assertEqual(len(days["2026-08-03"]), 73)         # 15:20 and 15:25 empty, still a usable day
        full, short = tm.full_sessions(days, "2026-10-19")
        self.assertIn("2026-08-03", [d for d, _ in full])
        self.assertTrue(all(len(b) == 72 for _, b in full))
        self.assertEqual(short, [{"date": "2026-10-15", "bars": 72}])   # a hole before 15:10

    def test_now_pins_the_clock(self):
        bars = tm.parse_bars(self.result, tm.parse_now("2026-10-21 10:12"))[1]
        today = [b for b in bars if b["date"] == "2026-10-21"]
        self.assertEqual(len(today), 11)                       # 09:15 to 10:05 have closed
        p = plan(date="2026-10-21", entry=1219.0, stop=1212.0, target=1226.0, entry_time="10:15 AM", entry_bar=None,
                 stop_rule="pct")
        with self.assertRaises(tm.TMError) as cm:
            machine(p, now=tm.parse_now("2026-10-21 10:12"))
        self.assertIn("not in the data", str(cm.exception))
        self.assertIn("10:05 bar", str(cm.exception))

    def test_ist_is_fixed_utc_plus_5_30(self):
        ts = stamp(2026, 10, 21, 9, 15)
        self.assertEqual(ist(ts).strftime("%H:%M"), "09:15")
        self.assertEqual(tm.ist_to_utc(tm.to_ist(tm.utc_of(ts))), tm.utc_of(ts))
        self.assertEqual(tm.parse_now("2026-10-21 10:15"), tm.parse_now("2026-10-21T04:45Z"))
        # no daylight saving: the offset is the same in July and in January
        jan = tm.parse_now("2027-01-04 09:15")
        self.assertEqual((tm.to_ist(jan) - jan).total_seconds(), 5.5 * 3600)

    def test_bars_outside_09_15_to_15_30_are_dropped(self):
        stamps = [stamp(2026, 10, 21, 9, 15),
                  stamp(2026, 10, 21, 9, 10),     # pre-open
                  stamp(2026, 10, 21, 15, 30)]    # the close itself: no bar starts then
        res = {"meta": {"symbol": "X.NS"}, "timestamp": stamps,
               "indicators": {"quote": [{"open": [1] * 3, "high": [1] * 3, "low": [1] * 3, "close": [1] * 3,
                                         "volume": [0] * 3}]}}
        meta, bars, dropped = tm.parse_bars(res, tm.parse_now("2026-10-22T00:00Z"))
        self.assertEqual([(b["start"], b["slot"]) for b in bars], [("09:15", 0)])
        self.assertEqual(dropped["outside_hours"], 2)

    def test_a_muhurat_style_short_day_is_left_out(self):
        def cut(res):  # keep only 18:15 to 19:15 style short session: here, 2026-09-04 cut to 12 bars
            keep_bars(res, lambda ts: not (ist(ts).date().isoformat() == "2026-09-04" and ist(ts).hour >= 10))
        doc = machine(text=edited(cut), replays=300)
        self.assertEqual(doc["mc"]["pool_sessions"], 56)
        self.assertIn({"date": "2026-09-04", "bars": 9}, doc["data"]["short_sessions_left_out"])
        self.assertNotIn("2026-09-04", [t["date"] for t in doc["history"]["trades"]])
        self.assertIn("Left out 2 short session", "\n".join(tm.report(doc)))

    def test_today_is_not_in_the_pool(self):
        doc = machine(replays=200)
        self.assertEqual(doc["mc"]["pool_to"], "2026-10-16")
        self.assertNotIn("2026-10-19", [t["date"] for t in doc["history"]["trades"]])
        self.assertNotIn("2026-10-21", [t["date"] for t in doc["history"]["trades"]])

    def test_a_missing_price_is_dropped(self):
        def hole(res):
            res["indicators"]["quote"][0]["close"][5] = None      # 2026-07-27 09:40
        doc = machine(text=edited(hole), replays=200)
        self.assertEqual(doc["data"]["dropped"]["no_price"], 111)
        self.assertEqual(doc["mc"]["pool_sessions"], 56)           # 2026-07-27 now has a hole

    def test_empty_and_broken_data(self):
        empty = json.dumps({"chart": {"result": [{"meta": {"symbol": "RELIANCE.NS"}, "timestamp": [],
                                                  "indicators": {"quote": [{}]}}], "error": None}})
        with self.assertRaises(tm.TMError) as cm:
            machine(text=empty)
        self.assertIn("no complete 5-minute bars", str(cm.exception))
        gone = json.dumps({"chart": {"result": None, "error": {"code": "Not Found",
                                                               "description": "No data found, symbol may be delisted"}}})
        with self.assertRaises(tm.TMError) as cm:
            machine(text=gone)
        self.assertIn("No data found", str(cm.exception))
        with self.assertRaises(tm.TMError):
            machine(text="<html>rate limited</html>")

    def test_fewer_than_20_sessions_is_refused(self):
        def trim(res):
            keep_bars(res, lambda ts: ist(ts).date().isoformat() >= "2026-09-18")
        with self.assertRaises(tm.TMError) as cm:
            machine(text=edited(trim))
        self.assertIn("only 19 full session(s)", str(cm.exception))
        self.assertIn("at least 20", str(cm.exception))

        def twenty(res):
            keep_bars(res, lambda ts: ist(ts).date().isoformat() >= "2026-09-17")
        self.assertEqual(machine(text=edited(twenty), replays=200)["mc"]["pool_sessions"], 20)

    def test_the_data_must_be_the_plans_ticker(self):
        with self.assertRaises(tm.TMError) as cm:
            machine(plan(symbol="TCS"))
        self.assertIn("data is for RELIANCE.NS", str(cm.exception))
        with gzip.open(TCS, "rt", encoding="utf-8") as fh:
            tcs = fh.read()
        with self.assertRaises(tm.TMError):
            machine(plan(), text=tcs)


class Calendar(unittest.TestCase):
    def test_weekend_holiday_and_muhurat_are_refused(self):
        for date, words in (("2026-10-24", "Saturday"), ("2026-10-20", "Dussehra"), ("2026-11-10", "Diwali"),
                            ("2026-11-08", "Muhurat"), ("2026-01-26", "Republic Day")):
            with self.assertRaises(tm.TMError, msg=date) as cm:
                machine(plan(date=date), replays=10)
            self.assertIn(words, str(cm.exception), date)

    def test_the_holiday_list_and_the_override_file(self):
        self.assertEqual(len([d for d in tm.NSE_HOLIDAYS if d.startswith("2026")]), 15)
        for d in tm.NSE_HOLIDAYS:      # none of the listed days is a weekend
            self.assertLess(tm.datetime.date.fromisoformat(d).weekday(), 5, d)
        self.assertNotIn("2026-11-08", tm.NSE_HOLIDAYS)          # Sunday: Muhurat only
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "holidays.json")
            with open(p, "w") as fh:
                json.dump({"2027-03-22": "Holi (from the circular)"}, fh)
            h = tm.load_holidays(p)
            self.assertEqual(h["2027-03-22"], "Holi (from the circular)")
            self.assertEqual(h["2026-12-25"], "Christmas")
            self.assertEqual(tm.load_holidays(os.path.join(d, "none.json")), tm.NSE_HOLIDAYS)
        finally:
            shutil.rmtree(d)


class Costs(unittest.TestCase):
    def test_every_charge_for_a_round_trip(self):
        # 100 sh bought at 1000, sold at 1010: turnover 100,000 + 101,000
        c = tm.trade_costs(1000.0, 1010.0, 100)
        self.assertEqual(c["brokerage"], 40.0)                   # min(20, 0.03 %) twice, 0.03 % = 30 -> 20
        self.assertEqual(c["stt"], 25.25)                        # 0.025 % of the 101,000 sell side only
        self.assertEqual(c["exchange"], 5.97)                    # 0.00297 % of 201,000
        self.assertEqual(c["sebi"], 0.2)                         # Rs 10 a crore
        self.assertEqual(c["gst"], 8.31)                         # 18 % of 40 + 5.97 + 0.20
        self.assertEqual(c["stamp"], 3.0)                        # 0.003 % of the 100,000 buy side only
        self.assertAlmostEqual(c["total"], 40 + 25.25 + 5.9697 + 0.201 + 8.31073 + 3.0, places=3)

    def test_brokerage_is_capped_by_the_percentage_on_small_orders(self):
        c = tm.trade_costs(100.0, 100.0, 10)                     # Rs 1,000 a leg: 0.03 % = 0.30 each
        self.assertEqual(c["brokerage"], 0.6)

    def test_a_short_trade_pays_stt_on_the_entry_sell(self):
        long_ = tm.trade_costs(100.0, 101.0, 1000)
        short = tm.trade_costs(101.0, 100.0, 1000)              # (buy, sell) = (cover 100, short 101)? no: buy 101 sell 100
        self.assertEqual(long_["stt"], 25.25)
        self.assertEqual(short["stt"], 25.0)

    def test_bse_and_custom_rates(self):
        nse = tm.trade_costs(1000.0, 1000.0, 100)["exchange"]
        bse = tm.trade_costs(1000.0, 1000.0, 100, exchange="BSE")["exchange"]
        self.assertGreater(bse, nse)
        free = tm.trade_costs(1000.0, 1000.0, 100, {"brokerage_flat": 0, "stt_sell_pct": 0})
        self.assertEqual((free["brokerage"], free["stt"]), (0.0, 0.0))

    def test_rupee_grouping(self):
        self.assertEqual(tm.inr(1234567.5), "Rs 12,34,567.50")
        self.assertEqual(tm.inr(999), "Rs 999.00")
        self.assertEqual(tm.inr(1000), "Rs 1,000.00")
        self.assertEqual(tm.inr(100000), "Rs 1,00,000.00")
        self.assertEqual(tm.inr(-12345.6), "-Rs 12,345.60")
        self.assertEqual(tm.inr(2913.44), "Rs 2,913.44")

    def test_ticks(self):
        self.assertEqual(tm.tick_round(1227.82), 1227.8)
        self.assertEqual(tm.tick_round(1227.83), 1227.85)
        self.assertEqual(tm.tick_round(1227.825), 1227.85)
        self.assertEqual(tm.tick_away(1215.37, True), 1215.35)       # buy stop: down
        self.assertEqual(tm.tick_away(1215.37, False), 1215.4)       # sell stop: up
        self.assertEqual(tm.tick_away(1215.35, True), 1215.35)
        self.assertEqual(tm.tick_away(1215.35000001, True), 1215.35)
        self.assertEqual(tm.tick_away(1207.2999877929688, True), 1207.3)


class Plans(unittest.TestCase):
    def test_an_entry_not_in_the_data_is_refused(self):
        with self.assertRaises(tm.TMError) as cm:
            machine(plan(date="2026-10-22"))
        self.assertIn("not in the data", str(cm.exception))
        self.assertIn("no bars for that day", str(cm.exception))

    def test_plan_checks(self):
        cases = [
            (dict(entry_time="9:52 AM", entry_bar=None), "5-minute grid"),
            (dict(entry_time="3:30 PM", entry_bar=None), "between 9:20 AM and 3:10 PM"),
            (dict(entry_bar=7), "disagrees with itself"),
            (dict(entry_time=None, entry_bar=None), "entry_time"),
            (dict(interval="1m"), "7 days of 1-min bars"),
            (dict(stop=1230.0), "stop < entry < target"),
            (dict(side="short"), "buy or sell"),
            (dict(symbol=""), "trading symbol"),
            (dict(symbol="REL IANCE"), "trading symbol"),
            (dict(exchange="NYSE"), "NSE or BSE"),
            (dict(entry="abc"), "number for entry"),
            (dict(date="Oct 19"), "date like"),
            (dict(opening_range={"minutes": 7}), "multiple of 5"),
            (dict(qty="x"), "whole number"),
        ]
        for change, words in cases:
            with self.assertRaises(tm.TMError, msg=change) as cm:
                plan(**change)
            self.assertIn(words, str(cm.exception), change)

    def test_symbols_and_exchanges(self):
        self.assertEqual(plan(symbol="m&m")["yahoo_symbol"], "M&M.NS")
        self.assertEqual(plan(symbol="BAJAJ-AUTO")["yahoo_symbol"], "BAJAJ-AUTO.NS")
        p = plan(symbol="reliance.bo")
        self.assertEqual((p["symbol"], p["exchange"], p["yahoo_symbol"]), ("RELIANCE", "BSE", "RELIANCE.BO"))
        self.assertEqual(tm.normalize_plan(PLAN, exchange="BSE")["yahoo_symbol"], "RELIANCE.BO")
        self.assertEqual(tm.yahoo_symbol("TCS"), "TCS.NS")
        self.assertEqual(tm.yahoo_symbol("TCS", "BSE"), "TCS.BO")

    def test_qty_comes_from_the_plan_the_config_or_a_default(self):
        self.assertEqual((plan()["qty"], plan()["qty_from"]), (80, "plan"))
        p = tm.normalize_plan(dict(PLAN, qty=None), cfg={"max_loss_per_trade_inr": 500})
        self.assertEqual((p["qty"], p["qty_from"]), (40, "max_loss_per_trade_inr"))     # 500 // 12.45
        p = tm.normalize_plan(dict(PLAN, qty=None))
        self.assertEqual(p["qty"], 80)                                                  # 1000 // 12.45
        self.assertIn("default", p["qty_from"])
        p = tm.normalize_plan(dict(PLAN, qty=None), cfg={"costs": {"brokerage_flat": 0}})
        self.assertEqual(p["costs"]["brokerage_flat"], 0)
        self.assertEqual(p["costs"]["stt_sell_pct"], 0.025)

    def test_entry_bar_or_entry_time_alone(self):
        self.assertEqual(plan(entry_time=None)["entry_time"], "9:50 AM")
        self.assertEqual(plan(entry_bar=None)["entry_bar"], 6)
        self.assertEqual(plan(entry_time="09:50", entry_bar=None)["entry_bar"], 6)
        self.assertEqual(plan(entry_time="9:50am", entry_bar=None)["entry_bar"], 6)
        self.assertEqual(plan(entry_time="15:10", entry_bar=None)["entry_bar"], 70)

    def test_until_cuts_the_replay(self):
        doc = machine(until="15:00", replays=500)
        m = doc["mc"]
        self.assertEqual((m["until"], m["bars_left"], m["band_times"][-1]), ("15:00", 62, "15:00"))
        self.assertIn("still open at 3:00 PM", "\n".join(tm.report(doc)))
        self.assertEqual(machine(until="3:00 PM", replays=500)["mc"], m)
        self.assertEqual(machine(until="15:15", replays=100)["mc"]["until"], "15:15")
        for bad, words in (("9:50 AM", "nothing to replay"), ("15:30", "no later than 3:15 PM"),
                           ("15:12", "5-minute grid"), ("noon", "IST time")):
            with self.assertRaises(tm.TMError) as cm:
                machine(until=bad, replays=10)
            self.assertIn(words, str(cm.exception), bad)

    def test_an_entry_outside_its_bar_is_flagged(self):
        doc = machine(plan(entry=1250.0, stop=1240.0, target=1260.0), replays=200)
        self.assertIn("outside that bar's range", doc["warnings"][0])

    def test_the_stop_rule_is_worked_out_when_not_given(self):
        rule = machine(plan(stop_rule=None), replays=100)["history"]["rule"]
        self.assertEqual(rule["stop_rule"], "or_mid")
        rule = machine(plan(stop_rule=None, stop=1207.3, target=1248.3), replays=100)["history"]["rule"]
        self.assertEqual((rule["stop_rule"], rule["target_r"]), ("or_low", 1.0))   # 1227.8 - 1207.3 = 20.5
        rule = machine(plan(stop_rule="atr", stop=1215.0, target=1253.4), replays=100)["history"]["rule"]
        self.assertEqual((rule["stop_rule"], rule["target_r"]), ("pct", 2.0))
        self.assertAlmostEqual(rule["stop_pct"], 1.0426, places=3)

    def test_a_setup_other_than_orb_skips_the_history(self):
        doc = machine(plan(setup="flag"), replays=200)
        self.assertIsNone(doc["history"]["rule"])
        self.assertIn("orb", doc["history"]["note"])
        self.assertEqual(doc["mc"]["pool_sessions"], 57)
        self.assertIn("History: skipped", "\n".join(tm.report(doc)))

    def test_a_sell_plan_mirrors_the_rules(self):
        doc = machine(plan(side="sell", entry=1227.8, stop=1240.25, target=1215.35, stop_rule="or_high"),
                      replays=2000)
        m = doc["mc"]
        self.assertAlmostEqual(m["p_target"] + m["p_stop"] + m["p_neither"], 1.0, places=6)
        self.assertEqual(m["r_at_target"], 1.0)
        self.assertEqual(doc["history"]["rule"]["stop_rule"], "or_high")
        for t in doc["history"]["trades"]:
            self.assertTrue(t["target"] < t["entry"] < t["stop"], t)
        self.assertIn("below the entry", "\n".join(tm.report(doc)))
        # a short pays STT on the sell it opens with, so net R is still below gross R
        self.assertLess(m["net"]["r_net_at_target"], 1.0)

    def test_the_verdict_thresholds_at_1r(self):
        self.assertTrue(tm.verdict({"p_target": 0.30, "p_stop": 0.26}).startswith("Close to a coin flip"))
        self.assertTrue(tm.verdict({"p_target": 0.40, "p_stop": 0.30}).startswith("Leans toward the target"))
        self.assertTrue(tm.verdict({"p_target": 0.20, "p_stop": 0.30}).startswith("Leans toward the stop"))
        self.assertTrue(tm.verdict({"p_target": 0.60, "p_stop": 0.30}).startswith("Strongly toward the target"))
        self.assertEqual(tm.verdict({"p_target": 0.10, "p_stop": 0.60, "r_at_target": 1.0}),
                         "Strongly toward the stop: target first 10.0 % vs stop first 60.0 %.")
        self.assertEqual(tm.verdict({"p_target": 0.0, "p_stop": 0.0, "until": "15:10"}),
                         "No replay reached the target or the stop by 3:10 PM: the price at 3:10 PM decides every one.")

    def test_a_2r_target_is_judged_against_its_break_even(self):
        mc = {"p_target": 0.241, "p_stop": 0.505, "p_neither": 0.254, "r_at_target": 2.0, "avg_R": 0.095}
        self.assertEqual(tm.verdict(mc), "Close to break-even: at 2R the target has to come first in 33 % of the "
                                         "replays that hit one side; it did in 32 % (target first 24.1 % vs stop "
                                         "first 50.5 %).")
        self.assertEqual(tm.verdict_notes(mc), [])
        lean = dict(mc, p_target=0.15, p_stop=0.55)
        self.assertTrue(tm.verdict(lean).startswith("Leans toward the stop: at 2R the target has to come first in "
                                                    "33 % of the replays that hit one side; it did in 21 %"))
        self.assertEqual(tm.verdict_notes(lean), ["Average R is +0.095 all the same: the replays that hit neither "
                                                  "pull it the other way."])
        self.assertIn("at 1.5R the target has to come first in 40 %", tm.verdict(dict(mc, r_at_target=1.5)))

    def test_2r_on_the_fixture(self):
        doc = machine(plan(target=1252.7, stop_rule="or_mid"))      # 1215.35 stop, 2R target
        m = doc["mc"]
        self.assertEqual(m["r_at_target"], 2.0)
        self.assertIn("at 2R the target has to come first in 33 %", doc["verdict"])
        self.assertLess(m["net"]["avg_R_net"], m["avg_R"])


class Network(unittest.TestCase):
    def setUp(self):
        self.calls, self.sleeps, self.urls = [], [], []
        self._get, self._sleep = tm._get, tm._sleep
        tm._sleep = self.sleeps.append

    def tearDown(self):
        tm._get, tm._sleep = self._get, self._sleep

    def answer(self, codes):
        codes = list(codes)

        def fake(url, timeout=20):
            self.urls.append(url)
            self.calls.append(url.split(".finance")[0].split("//")[1])
            code = codes.pop(0)
            if code != 200:
                raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b""))
            return TEXT
        tm._get = fake

    def test_url_and_user_agent(self):
        self.assertEqual(tm.chart_url("RELIANCE.NS"),
                         "https://query2.finance.yahoo.com/v8/finance/chart/RELIANCE.NS?range=60d&interval=5m")
        self.assertIn("/chart/M%26M.NS?", tm.chart_url("m&m.ns", "query1"))
        self.assertIn("/chart/BAJAJ-AUTO.BO?", tm.chart_url("BAJAJ-AUTO.BO"))
        self.assertEqual(tm.UA, "Mozilla/5.0 (compatible; trader-in-skill/1.0; +local)")

    def test_429_waits_retries_then_falls_back_to_query1(self):
        self.answer([429, 429, 200])
        self.assertEqual(tm.fetch_chart("RELIANCE"), TEXT)
        self.assertEqual(self.calls, ["query2", "query2", "query1"])
        self.assertEqual(self.sleeps, [tm.BACKOFF, tm.PAUSE])
        self.assertTrue(all("RELIANCE.NS" in u for u in self.urls))

    def test_bse_symbol_in_the_url(self):
        self.answer([200])
        tm.fetch_chart("TCS", "BSE")
        self.assertIn("/chart/TCS.BO?", self.urls[0])

    def test_one_429_then_ok(self):
        self.answer([429, 200])
        self.assertEqual(tm.fetch_chart("RELIANCE"), TEXT)
        self.assertEqual(self.calls, ["query2", "query2"])

    def test_5xx_falls_back(self):
        self.answer([503, 200])
        self.assertEqual(tm.fetch_chart("RELIANCE"), TEXT)
        self.assertEqual(self.calls, ["query2", "query1"])

    def test_rate_limited_everywhere_is_one_plain_line(self):
        self.answer([429, 429, 429, 429])
        with self.assertRaises(tm.TMError) as cm:
            tm.fetch_chart("RELIANCE")
        self.assertIn("rate limiting", str(cm.exception))

    def test_404(self):
        self.answer([404])
        with self.assertRaises(tm.TMError) as cm:
            tm.fetch_chart("ZZZZ")
        self.assertIn("check the symbol", str(cm.exception))

    def test_run_over_the_network_path(self):
        self.answer([200])
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "plan.json")
            with open(p, "w") as fh:
                json.dump(PLAN, fh)
            code, text, _ = run(["run", "--plan", p, "--config", os.path.join(d, "none.json"),
                                 "--now", NOW, "--replays", "300"])
            self.assertEqual(code, 0)
            self.assertEqual(self.calls, ["query2"])
            self.assertIn("RELIANCE.NS", self.urls[0])
        finally:
            shutil.rmtree(d)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.plan = os.path.join(self.d, "trader-in", "plan.json")
        os.makedirs(os.path.dirname(self.plan))
        with open(self.plan, "w") as fh:
            json.dump(PLAN, fh, indent=2)
        self.out = os.path.join(self.d, "trader-in", "timemachine.json")
        self.none = os.path.join(self.d, "no-config.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_run_with_the_plan_end_to_end(self):
        code, text, err = run(["run", "--plan", self.plan, "--config", self.none, "--offline", REL, "--now", NOW,
                               "--write", self.out])
        self.assertEqual(code, 0, err)
        self.assertIn("target first   15.5 %", text)
        self.assertIn("Close to a coin flip: target first 15.5 % vs stop first 16.7 %.", text)
        self.assertIn("Wrote %s." % self.out, text)
        self.assertIn("/trader-in-budget", text)
        with open(self.out) as fh:
            doc = json.load(fh)
        self.assertEqual(sorted(k for k in ("plan", "mc", "history") if k in doc), ["history", "mc", "plan"])
        self.assertEqual(doc["created_by"], "trader-in-timemachine")
        self.assertEqual(doc["source"], "offline")
        self.assertEqual((doc["mc"]["p_target"], doc["mc"]["avg_R"]), (0.1554, -0.026))
        self.assertEqual((doc["history"]["triggered"], doc["history"]["avg_R"]), (27, 0.018))
        self.assertEqual(doc["plan"]["from"], self.plan)

    def test_json_output(self):
        code, text, _ = run(["run", "--plan", self.plan, "--config", self.none, "--offline", REL, "--now", NOW,
                             "--json"])
        self.assertEqual(code, 0)
        doc = json.loads(text)
        self.assertEqual(doc["mc"]["p_stop"], 0.167)
        self.assertNotIn("sample_paths", doc["mc"])
        self.assertEqual(doc["verdict"][:20], "Close to a coin flip")
        self.assertFalse(os.path.exists(self.out))

    def test_the_config_supplies_costs_and_qty(self):
        cfg = os.path.join(self.d, "config.json")
        with open(cfg, "w") as fh:
            json.dump({"max_loss_per_trade_inr": 500, "costs": {"brokerage_flat": 0, "stt_sell_pct": 0}}, fh)
        code, text, err = run(["run", "--symbol", "reliance", "--date", "2026-10-19", "--entry", "1227.80",
                               "--stop", "1215.35", "--target", "1240.25", "--entry-time", "9:50 AM",
                               "--config", cfg, "--offline", REL, "--now", NOW, "--json"])
        self.assertEqual(code, 0, err)
        doc = json.loads(text)
        n = doc["mc"]["net"]
        self.assertEqual(n["qty"], 40)
        self.assertLess(n["cost_at_target"], 6)      # no brokerage, no STT: only exchange, SEBI, GST, stamp

    def test_the_plan_as_flags_matches_the_file(self):
        code, text, err = run(["run", "--symbol", "reliance", "--date", "2026-10-19", "--entry", "1227.80",
                               "--stop", "1215.35", "--target", "1240.25", "--entry-time", "9:50 AM", "--qty", "80",
                               "--until", "15:10", "--config", self.none, "--offline", REL, "--now", NOW, "--json"])
        self.assertEqual(code, 0, err)
        doc = json.loads(text)
        self.assertEqual((doc["mc"]["p_target"], doc["mc"]["p_green"]), (0.1554, 0.4806))
        self.assertEqual(doc["plan"]["stop_rule"], "or_mid")
        self.assertEqual((doc["history"]["target"], doc["history"]["stop"], doc["history"]["avg_R"]), (13, 11, 0.018))
        code, _, err = run(["run", "--symbol", "RELIANCE", "--entry", "1227.8", "--offline", REL])
        self.assertEqual(code, 1)
        self.assertIn("--stop", err)

    def test_offline_folder_and_default_paths(self):
        shutil.copy(REL, self.d)
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            code, text, err = run(["run", "--offline", ".", "--now", NOW, "--replays", "500", "--write"])
            self.assertEqual(code, 0, err)
            self.assertTrue(os.path.exists(os.path.join("trader-in", "timemachine.json")))
            code, text, err = run(["chart", "--from"])
            self.assertEqual(code, 0, err)
            self.assertIn("* median", text)
            with open(os.path.join("trader-in", "timemachine.json")) as fh:
                self.assertEqual(json.load(fh)["mc"]["replays"], 500)
        finally:
            os.chdir(cwd)

    def test_errors_are_one_plain_line(self):
        for argv in (["run", "--plan", os.path.join(self.d, "nope.json")],
                     ["run", "--plan", self.plan, "--offline", os.path.join(self.d, "missing.json.gz")],
                     ["run", "--plan", self.plan, "--offline", REL, "--until", "9:00"],
                     ["run", "--plan", self.plan, "--offline", REL, "--until", "15:30"],
                     ["chart", "--from", os.path.join(self.d, "nope.json")]):
            code, text, err = run(argv)
            self.assertEqual(code, 1, argv)
            self.assertEqual(len(err.strip().splitlines()), 1, err)
            self.assertTrue(err.startswith("timemachine.py: "), err)
            self.assertNotIn("Traceback", err)
        self.assertEqual(run([])[0], 1)

    def test_chart(self):
        run(["run", "--plan", self.plan, "--config", self.none, "--offline", REL, "--now", NOW, "--write", self.out])
        code, text, _ = run(["chart", "--from", self.out])
        self.assertEqual(code, 0)
        lines = text.splitlines()
        self.assertIn("2,000 replay paths from the 9:50 AM entry (seed 19)", lines[0])
        self.assertTrue(any(l.startswith("  1240.25 |") and l.endswith("  target") for l in lines))
        self.assertTrue(any(l.startswith("  1215.35 |") and l.endswith("  stop") for l in lines))
        self.assertTrue(any(l.startswith("  1227.80 |*") and l.endswith("  entry") for l in lines))
        self.assertIn("9:50", text)
        self.assertIn("3:10", text)
        self.assertEqual(lines[-2:], ["Close to a coin flip: target first 15.5 % vs stop first 16.7 %.",
                                      "67.8 % of the replays hit neither by 3:10 PM; the price at 3:10 PM decides those."])
        code, again, _ = run(["chart", "--plan", self.plan, "--config", self.none, "--offline", REL, "--now", NOW])
        self.assertEqual(again, text)


if __name__ == "__main__":
    unittest.main()
