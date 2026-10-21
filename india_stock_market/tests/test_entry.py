"""trader-in-entry tests. Fixtures in tests/fixtures/trader-in-entry/:

RELIANCE-2026-10-19-5m.json  REAL: RELIANCE.NS five-minute bars for Mon 2026-10-19 (75 bars,
                             09:15-15:25 IST), fetched from Yahoo's v8 chart API (range=5d,
                             interval=5m) on 2026-10-21 and cut to that one session. Trimmed
                             meta; previousClose is the real 2026-10-16 daily close (1211.2);
                             regularMarketTime is set to 15:29:59 IST of that session (the
                             original answer carried the 21 Oct time). The 09:15 bar has
                             volume 0 and the 15:20 bar is a null bar: both are what Yahoo sent.
TCS-2026-10-19-5m.json       REAL, same recipe (TCS.NS).
SBIN-2026-10-19-5m.json      REAL, same recipe (SBIN.NS).
HDFCBANK-2026-10-21-5m.json  REAL, same recipe (HDFCBANK.NS, 2026-10-21).
DEMO-1m-synthetic.json       SYNTHETIC one-minute bars (not market data), the US pack's demo
                             shifted to the 09:15 IST open: a wick above the range high, a
                             close AT the high, a null bar, a live tick.

Tests that need a "live" chart (an in-progress bar and Yahoo's live tick) cut the real RELIANCE
bars at a clock time and append a SYNTHETIC tick: see live_cut(). Nothing here was fetched
mid-session, so those two details are built, not recorded.
"""

import copy
import datetime
import gzip
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX, ROOT

entry = load("trader-in-entry", "entry")

EDIR = os.path.join(FIX, "trader-in-entry")
REL = os.path.join(EDIR, "RELIANCE-2026-10-19-5m.json")
TCS = os.path.join(EDIR, "TCS-2026-10-19-5m.json")
SBIN = os.path.join(EDIR, "SBIN-2026-10-19-5m.json")
DEMO = os.path.join(EDIR, "DEMO-1m-synthetic.json")
OPEN_TS = 1792381500       # 2026-10-19 09:15 IST = 03:45 UTC
DT = datetime.datetime


def ist(text):
    return entry.parse_now(text)


def doc(path=REL):
    with open(path) as fh:
        return json.load(fh)


def chart(d=None, sym="RELIANCE"):
    return entry.parse_chart(json.dumps(d if d is not None else doc()), sym)


def at(text, d=None, **kw):
    return entry.evaluate(chart(d), ist(text), **kw)


def shift_to(d, day):
    """The same session moved to another date (IST is UTC+5:30 all year: nothing else changes)."""
    d = copy.deepcopy(d)
    r = d["chart"]["result"][0]
    new_open = int((DT.combine(day, datetime.time(3, 45)) - DT(1970, 1, 1)).total_seconds())
    delta = new_open - OPEN_TS
    r["timestamp"] = [t + delta for t in r["timestamp"]]
    r["meta"]["regularMarketTime"] += delta
    return d


def no_breakout(d=None):
    """Every bar after the range stays under the 1223.40 high."""
    d = copy.deepcopy(d if d is not None else doc())
    q = d["chart"]["result"][0]["indicators"]["quote"][0]
    for i in range(3, len(q["close"])):
        if q["close"][i] is not None:
            q["close"][i] = min(q["close"][i], 1223.00)
            q["high"][i] = min(q["high"][i], 1223.30)
            q["open"][i] = min(q["open"][i], 1223.00)
    return d


def live_cut(d, last_bar_start_slot, tick_secs_after_open):
    """SYNTHETIC live view: bars up to and including slot N (that last bar is still
    in progress), Yahoo's last trade at open + tick_secs_after_open, plus a live tick bar there."""
    d = copy.deepcopy(d)
    r = d["chart"]["result"][0]
    keep = [i for i, t in enumerate(r["timestamp"]) if t <= OPEN_TS + last_bar_start_slot * 300]
    r["timestamp"] = [r["timestamp"][i] for i in keep]
    q = r["indicators"]["quote"][0]
    for k in q:
        q[k] = [q[k][i] for i in keep]
    tick = OPEN_TS + tick_secs_after_open
    r["meta"]["regularMarketTime"] = tick
    if tick % 300:
        r["timestamp"].append(tick)
        for k in ("open", "high", "low", "close"):
            q[k].append(q["close"][-1])
        q["volume"].append(0)
    return d


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = entry.main(argv)
    return code, out.getvalue(), err.getvalue()


class TheDay(unittest.TestCase):
    def test_triggers_at_0950_on_the_0945_bar(self):
        r = at("2026-10-19 09:52")
        self.assertEqual(r["status"], "triggered")
        self.assertEqual(r["symbol"], "RELIANCE")
        self.assertEqual(r["yahoo_symbol"], "RELIANCE.NS")
        self.assertEqual(r["opening_range"]["high"], 1223.4)
        self.assertEqual(r["opening_range"]["low"], 1207.3)
        self.assertEqual(r["opening_range"]["bars"], 3)
        t = r["trigger"]
        self.assertEqual(t["time"], "9:50 AM")
        self.assertEqual(t["bar_start"], "09:45")
        self.assertEqual(t["bar_index"], 6)
        self.assertEqual(t["price"], 1227.8)
        self.assertEqual(t["close"], 1227.800048828125)
        self.assertEqual(t["pct_over"], 0.36)
        self.assertEqual(r["level"], 1223.4)
        self.assertEqual(r["prev_close"], 1211.2)

    def test_at_0948_the_0945_bar_is_still_forming(self):
        r = at("2026-10-19 09:48")
        self.assertEqual(r["status"], "waiting")
        self.assertIsNone(r["trigger"])
        self.assertEqual(r["last"]["bar_start"], "09:40")
        self.assertEqual(r["last"]["close"], 1221.8)
        self.assertEqual(r["forming"]["bar_start"], "09:45")
        self.assertIn("Rs 1.60 under the range high Rs 1,223.40", r["reason"])
        self.assertEqual(at("2026-10-19 09:49:59")["status"], "waiting")

    def test_before_the_open_and_while_the_range_forms(self):
        r = at("2026-10-19 09:05")
        self.assertEqual((r["status"], r["phase"]), ("waiting", "pre-open"))
        self.assertIn("NSE opens at 9:15", r["reason"])
        r = at("2026-10-19 09:29")
        self.assertEqual((r["status"], r["phase"]), ("waiting", "forming"))
        self.assertEqual(r["opening_range"]["bars"], 2)
        self.assertFalse(r["opening_range"]["complete"])
        r = at("2026-10-19 09:31")
        self.assertEqual((r["status"], r["phase"]), ("waiting", "open"))
        self.assertEqual(r["opening_range"]["bars"], 3)

    def test_the_live_tick_and_the_in_progress_bar_are_dropped(self):
        live = live_cut(doc(), 18, 94 * 60 + 45)       # 10:45 bar in progress, last trade 10:49:45
        c = chart(live)
        self.assertEqual(c["bars"][-1]["t"], OPEN_TS + 94 * 60 + 45)      # the tick is in the file
        r = entry.evaluate(c, entry.utc_of(c["data_time"]))               # read as of the file's own time
        self.assertEqual(r["now"], "2026-10-19 10:49:45")
        self.assertEqual(r["_bars"][-1]["slot"], 17)                      # the 10:40 bar
        self.assertEqual(r["forming"]["bar_start"], "10:45")
        self.assertEqual(r["bars_closed"], 18)
        # 10:50: closed by the clock, but Yahoo's last trade (10:49:45) is before its close
        r = entry.evaluate(c, ist("2026-10-19 10:50"))
        self.assertEqual(r["_bars"][-1]["slot"], 17)
        self.assertIn("Yahoo's last trade is 10:49:45", r["lag_note"])
        # a minute later with no newer trade it counts; the 10:49:45 tick never becomes a bar
        r = entry.evaluate(c, ist("2026-10-19 10:51"))
        self.assertEqual(r["_bars"][-1]["slot"], 18)
        self.assertEqual(r["bars_closed"], 19)
        self.assertTrue(all(b["t"] % 300 == 0 for b in r["_bars"]))

    def test_a_null_bar_is_dropped(self):
        r = at("2026-10-19 16:00")
        slots = [b["slot"] for b in r["_bars"]]
        self.assertNotIn(73, slots)                    # the 15:20 bar came as nulls
        self.assertEqual(slots[-1], 74)                # the 15:25 bar, the last of the session

    def test_after_the_close_it_stays_triggered_and_says_it_is_late(self):
        r = at("2026-10-19 15:35")
        self.assertEqual((r["status"], r["phase"]), ("triggered", "after-close"))
        self.assertEqual(r["trigger"]["time"], "9:50 AM")
        text = "\n".join(entry.describe(r))
        self.assertIn("minutes ago", text)
        self.assertNotIn("This is the moment", text)


class Rules(unittest.TestCase):
    def test_volume_confirmation_moves_the_trigger(self):
        c = chart(doc(SBIN), "SBIN")
        now = ist("2026-10-19 12:00")
        r = entry.evaluate(c, now)
        self.assertEqual((r["trigger"]["time"], r["trigger"]["bar_index"], r["trigger"]["price"]),
                         ("9:35 AM", 3, 978.95))
        self.assertEqual(r["opening_range"]["avg_volume"], 232453)
        r = entry.evaluate(c, now, min_volume_x=1.5)
        self.assertEqual((r["trigger"]["time"], r["trigger"]["bar_index"], r["trigger"]["price"]),
                         ("9:40 AM", 4, 979.15))
        self.assertEqual(r["trigger"]["volume_x"], 1.73)
        r = entry.evaluate(c, now, min_volume_x=2)
        self.assertEqual((r["trigger"]["time"], r["trigger"]["price"], r["trigger"]["volume_x"]),
                         ("9:50 AM", 980.5, 2.21))
        r = entry.evaluate(c, ist("2026-10-19 09:36"), min_volume_x=1.5)
        self.assertEqual(r["status"], "waiting")
        self.assertIn("1.33x the range's volume, under your 1.50x", r["reason"])

    def test_thin_breakout_that_never_gets_volume_expires(self):
        r = entry.evaluate(chart(doc(TCS), "TCS"), ist("2026-10-19 15:00"), min_volume_x=1)
        self.assertEqual(r["status"], "expired")
        r = entry.evaluate(chart(doc(TCS), "TCS"), ist("2026-10-19 15:00"))
        self.assertEqual((r["trigger"]["time"], r["trigger"]["volume_x"]), ("9:45 AM", 0.64))

    def test_level_setup(self):
        r = at("2026-10-19 10:30", setup="level", level=1225)
        self.assertEqual(r["trigger"]["time"], "9:50 AM")
        self.assertEqual(r["trigger"]["bar_index"], 6)
        self.assertEqual(r["trigger"]["price"], 1227.8)
        # a level under the open: the first eligible close is the 09:25 bar's, at 09:30 (no_entries_before)
        r = at("2026-10-19 10:30", setup="level", level=1200)
        self.assertEqual((r["trigger"]["time"], r["trigger"]["bar_index"]), ("9:30 AM", 2))
        with self.assertRaises(entry.EntryError):
            at("2026-10-19 10:30", setup="level")

    def test_no_breakout_waits_then_expires_at_1445(self):
        d = no_breakout()
        r = at("2026-10-19 10:49", d)
        self.assertEqual(r["status"], "waiting")
        self.assertEqual(at("2026-10-19 14:44", d)["status"], "waiting")
        r = at("2026-10-19 14:45", d)
        self.assertEqual(r["status"], "expired")
        self.assertIn("by 14:45", r["reason"])
        self.assertIn("15:15-15:20", r["reason"])
        self.assertEqual((r["no_entries_before"], r["no_entries_after"]), ("09:30", "14:45"))
        self.assertEqual(at("2026-10-19 15:45", d)["phase"], "after-close")

    def test_the_bar_closing_at_the_cutoff_still_counts_when_yahoo_lags(self):
        d = live_cut(no_breakout(), 17, 89 * 60 + 40)     # live: up to the 10:40 bar, last trade 10:44:40
        cfg = {"no_entries_before": "09:30", "no_entries_after": "10:45"}
        c = chart(d)
        r = entry.evaluate(c, ist("2026-10-19 10:45:10"), cfg=cfg)       # the 10:40 bar closed by the clock only
        self.assertEqual(r["status"], "waiting")
        self.assertIn("Yahoo's last trade is 10:44:40", r["lag_note"])
        self.assertEqual(entry.evaluate(c, ist("2026-10-19 10:46"), cfg=cfg)["status"], "expired")

    def test_config_cutoff(self):
        cfg = {"no_entries_before": "09:30", "no_entries_after": "09:45"}
        r = at("2026-10-19 09:52", cfg=cfg)
        self.assertEqual(r["status"], "expired")
        cfg = {"no_entries_before": "10:00", "no_entries_after": "14:45"}
        r = at("2026-10-19 09:58", cfg=cfg)
        self.assertEqual(r["status"], "waiting")      # the 09:50 and 09:55 closes are above, but before 10:00
        self.assertIn("no entries before 10:00", r["reason"])
        # a cutoff after the close is held at the close
        r = at("2026-10-19 10:30", cfg={"no_entries_before": "09:30", "no_entries_after": "17:00"})
        self.assertEqual(r["no_entries_after"], "15:30")

    def test_bad_inputs(self):
        with self.assertRaises(entry.EntryError):
            at("2026-10-19 09:52", or_minutes=7)
        with self.assertRaises(entry.EntryError):
            at("2026-10-19 09:52", interval="15m")
        with self.assertRaises(entry.EntryError):
            entry.parse_now("tomorrow")
        with self.assertRaises(entry.EntryError):
            entry.parse_hhmm("25:00", "x")
        self.assertEqual(entry.parse_now("2026-10-19 10:15"), DT(2026, 10, 19, 4, 45))
        self.assertEqual(entry.parse_now("2026-10-19T04:45:00Z"), DT(2026, 10, 19, 4, 45))
        self.assertEqual(entry.parse_now("2026-10-19 10:15 IST"), DT(2026, 10, 19, 4, 45))

    def test_or_minutes_30(self):
        r = at("2026-10-19 10:49", or_minutes=30)
        self.assertEqual(r["opening_range"]["bars"], 6)
        self.assertEqual(r["opening_range"]["high"], 1223.4)         # the 09:45 bar is outside a 30-minute range
        self.assertEqual(r["trigger"]["time"], "9:50 AM")


class OneMinute(unittest.TestCase):
    """SYNTHETIC bars: the US demo moved to the 09:15 IST open."""

    def c(self):
        return entry.parse_chart(json.dumps(doc(DEMO)), "DEMO")

    def test_wick_and_close_at_the_high_do_not_trigger(self):
        c = self.c()
        r = entry.evaluate(c, entry.utc_of(c["data_time"]), interval="1m")
        self.assertEqual(r["now"], "2026-10-19 09:51:30")
        self.assertEqual(r["opening_range"], {"high": 100.5, "low": 99.0, "minutes": 15, "bars": 15, "of": 15,
                                              "complete": True, "avg_volume": 10667})
        t = r["trigger"]
        self.assertEqual((t["time"], t["bar_start"], t["bar_index"], t["price"]), ("9:44 AM", "09:43", 28, 100.62))
        r = entry.evaluate(c, ist("2026-10-19 09:43:59"), interval="1m")
        self.assertEqual(r["status"], "waiting")
        self.assertEqual(r["forming"]["bar_start"], "09:43")
        self.assertEqual(r["last"]["close"], 100.5)             # the 09:42 bar closed AT the high

    def test_null_bar_tick_and_volume(self):
        c = self.c()
        r = entry.evaluate(c, entry.utc_of(c["data_time"]), interval="1m", min_volume_x=2)
        self.assertEqual((r["trigger"]["time"], r["trigger"]["bar_index"]), ("9:47 AM", 31))
        slots = [b["slot"] for b in r["_bars"]]
        self.assertNotIn(19, slots)                               # 09:34 came as nulls
        self.assertEqual(slots[-1], 35)                           # 09:51 still forming, 09:51:30 tick dropped
        self.assertEqual(r["forming"]["bar_start"], "09:51")

    def test_the_file_and_the_interval_must_agree(self):
        code, _, err = run(["check", "DEMO", "--offline", DEMO])
        self.assertEqual(code, 1)
        self.assertIn("1m bars, not 5m", err)


class Calendar(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.d)             # so a stray trader-in/holidays.json never leaks in

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)

    def test_ist_has_no_daylight_saving(self):
        for day in (datetime.date(2026, 3, 9), datetime.date(2026, 7, 6), datetime.date(2026, 12, 7)):
            r = entry.evaluate(chart(shift_to(doc(), day)), ist("%s 09:52" % day))
            self.assertEqual(r["status"], "triggered", day)
            self.assertEqual(r["trigger"]["time"], "9:50 AM", day)
            self.assertEqual(entry.evaluate(chart(shift_to(doc(), day)), ist("%s 09:48" % day))["status"], "waiting", day)
        self.assertEqual(ist("2026-12-07 10:15"), DT(2026, 12, 7, 4, 45))
        self.assertEqual(entry.to_ist(DT(2026, 7, 6, 4, 45)), DT(2026, 7, 6, 10, 15))
        self.assertEqual(entry.ist_to_utc(DT(2026, 7, 6, 10, 15)), DT(2026, 7, 6, 4, 45))
        self.assertEqual(entry.ts_to_ist(OPEN_TS), DT(2026, 10, 19, 9, 15))

    def test_the_holiday_list(self):
        self.assertEqual(sorted(entry.NSE_HOLIDAYS)[:3], ["2026-01-26", "2026-03-03", "2026-03-26"])
        self.assertEqual(len([k for k in entry.NSE_HOLIDAYS if k.startswith("2026")]), 15)
        for d in entry.NSE_HOLIDAYS:
            self.assertLess(datetime.date.fromisoformat(d).weekday(), 5, d)
        self.assertEqual(entry.session(datetime.date(2026, 10, 19)), (datetime.time(9, 15), datetime.time(15, 30)))
        self.assertIsNone(entry.session(datetime.date(2026, 11, 8)))        # Diwali Laxmi Pujan, a Sunday: muhurat only

    def test_closed_days_and_empty_data(self):
        r = at("2026-10-17 10:30")
        self.assertEqual((r["status"], r["phase"]), ("no-data", "closed"))
        self.assertEqual(r["next_open"], "2026-10-19 09:15")
        r = at("2026-10-20 10:30")                                   # Dussehra
        self.assertIn("Dussehra", r["reason"])
        self.assertEqual(r["next_open"], "2026-10-21 09:15")
        self.assertIn("NSE holiday: Dussehra", "\n".join(entry.describe(r)))
        empty = copy.deepcopy(doc())
        res = empty["chart"]["result"][0]
        del res["timestamp"]
        res["indicators"] = {"quote": [{}]}
        r = at("2026-10-19 09:52", empty)
        self.assertEqual((r["status"], r["phase"]), ("no-data", "open"))
        r = at("2026-10-21 10:15")                                   # the file holds Monday's bars only
        self.assertEqual(r["status"], "no-data")

    def test_calendar_known_and_the_override_file(self):
        self.assertTrue(at("2026-10-19 09:52")["calendar_known"])
        r = at("2027-03-01 10:30")
        self.assertFalse(r["calendar_known"])
        self.assertIn("holidays.json", "\n".join(entry.describe(r)))
        os.mkdir("trader-in")
        with open(os.path.join("trader-in", "holidays.json"), "w") as fh:
            json.dump({"2027-03-01": "Holi (from the NSE circular)"}, fh)
        r = at("2027-03-01 10:30")
        self.assertTrue(r["calendar_known"])
        self.assertIn("Holi (from the NSE circular)", r["reason"])

    def test_yahoo_errors(self):
        bad = json.dumps({"chart": {"result": None, "error": {"code": "Not Found",
                                                              "description": "No data found, symbol may be delisted"}}})
        with self.assertRaises(entry.EntryError) as cm:
            entry.parse_chart(bad, "ZZZZ")
        self.assertIn("No data found", str(cm.exception))
        with self.assertRaises(entry.EntryError):
            entry.parse_chart("<html>", "RELIANCE")


class Symbols(unittest.TestCase):
    def test_exchange_suffix_and_escaping(self):
        self.assertEqual(entry.split_symbol("reliance"), ("RELIANCE", "RELIANCE.NS"))
        self.assertEqual(entry.split_symbol("RELIANCE", "BSE"), ("RELIANCE", "RELIANCE.BO"))
        self.assertEqual(entry.split_symbol("tcs.bo"), ("TCS", "TCS.BO"))
        self.assertEqual(entry.split_symbol("M&M"), ("M&M", "M&M.NS"))
        self.assertEqual(entry.split_symbol("BAJAJ-AUTO")[1], "BAJAJ-AUTO.NS")
        self.assertEqual(entry.split_symbol("^NSEI"), ("^NSEI", "^NSEI"))
        self.assertEqual(entry.chart_path("M&M", "1d", "5m"), "/v8/finance/chart/M%26M.NS?range=1d&interval=5m")
        self.assertEqual(entry.chart_path("RELIANCE", "5d", "5m", "BSE"), "/v8/finance/chart/RELIANCE.BO?range=5d&interval=5m")
        self.assertEqual(entry.chart_path("^NSEI", "1d", "5m"), "/v8/finance/chart/^NSEI?range=1d&interval=5m")

    def test_indian_digit_grouping(self):
        self.assertEqual(entry.inr(1234567.5), "12,34,567.50")
        self.assertEqual(entry.inr(999), "999.00")
        self.assertEqual(entry.inr(1000), "1,000.00")
        self.assertEqual(entry.inr(100000), "1,00,000.00")
        self.assertEqual(entry.inr(12345678.9), "1,23,45,678.90")
        self.assertEqual(entry.rs(1227.8), "Rs 1,227.80")


class Network(unittest.TestCase):
    """Yahoo is never called: _open_url and _sleep are swapped for fakes."""

    def setUp(self):
        self.calls, self.sleeps = [], []
        self._open, self._sleep = entry._open_url, entry._sleep
        entry._sleep = lambda s: self.sleeps.append(s)
        with open(REL) as fh:
            self.body = fh.read()

    def tearDown(self):
        entry._open_url, entry._sleep = self._open, self._sleep

    def answers(self, *codes):
        seq = list(codes)

        def fake(url, timeout=20):
            self.calls.append(url)
            code = seq.pop(0)
            if code == 200:
                return self.body
            raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b'{"chart":{"result":null,'
                                                                           b'"error":{"description":"No data found"}}}'))
        entry._open_url = fake

    def test_url_and_429_retry_once_after_a_pause(self):
        self.answers(429, 200)
        c = entry.get_chart("RELIANCE", "5m", datetime.date(2026, 10, 19), today=datetime.date(2026, 10, 19))
        self.assertEqual(len(c["bars"]), 74)           # 75 slots, one null bar dropped
        self.assertEqual(self.calls, ["https://query2.finance.yahoo.com/v8/finance/chart/RELIANCE.NS?range=1d&interval=5m"] * 2)
        self.assertEqual(self.sleeps, [entry.BACKOFF])

    def test_bse_url(self):
        self.answers(200)
        with self.assertRaises(entry.EntryError) as cm:       # the body is NSE: a BSE ask must not accept it
            entry.get_chart("RELIANCE", "5m", datetime.date(2026, 10, 19), today=datetime.date(2026, 10, 19),
                            exchange="BSE")
        self.assertIn("holds RELIANCE.NS, not RELIANCE.BO", str(cm.exception))
        self.assertIn("/chart/RELIANCE.BO?", self.calls[0])

    def test_429_twice_falls_back_to_query1(self):
        self.answers(429, 429, 200)
        entry.get_chart("RELIANCE", "5m", datetime.date(2026, 10, 19), today=datetime.date(2026, 10, 19))
        self.assertEqual([u.split("/")[2] for u in self.calls],
                         ["query2.finance.yahoo.com", "query2.finance.yahoo.com", "query1.finance.yahoo.com"])

    def test_5xx_falls_back_without_waiting(self):
        self.answers(503, 200)
        entry.get_chart("RELIANCE", "5m", datetime.date(2026, 10, 19), today=datetime.date(2026, 10, 19))
        self.assertEqual(self.sleeps, [])
        self.assertIn("query1", self.calls[1])

    def test_still_busy_is_one_plain_error(self):
        self.answers(429, 429, 429, 429)
        code, out, err = run(["check", "RELIANCE", "--now", "2026-10-19 09:52"])
        self.assertEqual(code, 1)
        self.assertIn("HTTP 429", err)
        self.assertNotIn("Traceback", err)

    def test_unknown_ticker_404(self):
        self.answers(404)
        with self.assertRaises(entry.EntryError) as cm:
            entry.get_chart("ZZZZ", "5m", datetime.date(2026, 10, 19), today=datetime.date(2026, 10, 19))
        self.assertIn("No data found", str(cm.exception))

    def test_ranges_for_past_sessions(self):
        today = datetime.date(2026, 10, 21)
        self.assertEqual(entry.chart_range(today, today, "5m"), "1d")
        self.assertEqual(entry.chart_range(datetime.date(2026, 10, 19), today, "5m"), "5d")
        self.assertEqual(entry.chart_range(datetime.date(2026, 10, 1), today, "5m"), "1mo")
        self.assertEqual(entry.chart_range(datetime.date(2026, 8, 31), today, "5m"), "60d")
        with self.assertRaises(entry.EntryError):
            entry.chart_range(datetime.date(2026, 10, 1), today, "1m")


def live_provider(d, lag_until=None, calls=None):
    """Bars the way Yahoo serves them at `now` (built from the real RELIANCE bars): closed bars
    final, the in-progress bar SYNTHETICALLY spiking to 1225.00 (above the 1223.40 high, then it
    closes under), plus a live tick. lag_until: before this UTC time Yahoo's last trade lags 30 s."""
    base = chart(d)

    def provider(now):
        if calls is not None:
            calls.append(now)
        nts = entry.ts_of(now)
        lagging = lag_until is not None and now < lag_until
        data_ts = nts - 30 if lagging else nts
        bars = []
        for b in base["bars"]:
            if b["t"] % 300 or b["t"] > data_ts:
                continue
            b = dict(b)
            if b["t"] + 300 > data_ts:
                b["c"], b["h"] = 1225.00, max(b["h"], 1225.00)
            bars.append(b)
        if data_ts % 300:
            bars.append({"t": data_ts, "o": 1225.0, "h": 1225.0, "l": 1225.0, "c": 1225.0, "v": 0})
        return {"symbol": "RELIANCE.NS", "meta": {}, "bars": bars, "prev_close": 1211.2, "data_time": data_ts}
    return provider


class Watch(unittest.TestCase):
    OPTS = {"setup": "orb", "or_minutes": 15, "interval": "5m", "level": None, "min_volume_x": None, "cfg": None}

    def loop(self, provider, start, **kw):
        clock = entry.SimClock(ist(start))
        lines, fired = [], []
        code, res = entry.watch_loop(provider, clock.now, clock.sleep, lines.append, dict(self.OPTS),
                                     on_trigger=lambda r, now: fired.append((r, now)), **kw)
        return code, res, lines, fired, clock

    def hms(self, calls):
        return [entry.to_ist(c).strftime("%H:%M:%S") for c in calls]

    def test_fires_on_the_first_closed_bar_not_the_spike_in_progress(self):
        calls = []
        code, res, lines, fired, clock = self.loop(live_provider(doc(), calls=calls), "2026-10-19 09:42", every=60)
        self.assertEqual(code, 0)
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0][0]["trigger"]["time"], "9:50 AM")
        self.assertEqual(fired[0][0]["trigger"]["price"], 1227.8)
        # 09:42 (09:40 bar spiking to 1225 in progress), 09:45:02 (that bar closed 1221.80), 09:50:02
        self.assertEqual(self.hms(calls), ["09:42:00", "09:45:02", "09:50:02"])
        text = "\n".join(lines)
        self.assertIn("9:40 bar  closed Rs 1,221.80  Rs 1.60 under Rs 1,223.40", text)
        self.assertIn("9:45 bar  closed Rs 1,227.80  TRIGGERED", text)
        self.assertEqual(text.count("TRIGGERED"), 1)

    def test_waits_for_yahoo_to_catch_up(self):
        lag = ist("2026-10-19 09:50:30")
        calls = []
        code, res, lines, fired, clock = self.loop(live_provider(doc(), lag_until=lag, calls=calls),
                                                   "2026-10-19 09:47", every=30)
        self.assertEqual(code, 0)
        self.assertEqual(self.hms(calls), ["09:47:00", "09:50:02", "09:50:32"])   # 09:50:02: Yahoo still at 09:49:32
        self.assertEqual(fired[0][0]["trigger"]["time"], "9:50 AM")

    def test_from_before_the_open_prints_the_range_bar_by_bar(self):
        code, res, lines, fired, clock = self.loop(live_provider(doc()), "2026-10-19 09:00", every=30)
        self.assertEqual(code, 0)
        text = "\n".join(lines)
        self.assertIn("not open yet", lines[0])
        self.assertIn(" 9:25 bar  closed Rs 1,208.40  opening range set: high Rs 1,223.40, low Rs 1,207.30", text)
        self.assertEqual(sum(1 for x in lines if " bar  closed " in x), 7)    # 9:15 ... 9:45, one line each

    def test_a_computer_that_dozes_off_catches_up_when_it_wakes(self):
        class Dozing(entry.SimClock):
            naps = 0

            def sleep(self, seconds):
                entry.SimClock.sleep(self, seconds)
                self.naps += 1
                if self.naps == 2:                      # the laptop sleeps for 17 minutes mid-wait
                    self.t += datetime.timedelta(minutes=17)
        clock = Dozing(ist("2026-10-19 09:20"))
        calls, lines = [], []
        code, res = entry.watch_loop(live_provider(doc(), calls=calls), clock.now, clock.sleep, lines.append,
                                     dict(self.OPTS), every=30)
        self.assertEqual(code, 0)
        times = self.hms(calls)
        self.assertEqual(times[0], "09:20:00")
        self.assertNotIn("09:30:30", times)        # it did not keep polling through the nap
        text = "\n".join(lines)
        for start in (" 9:20", " 9:25", " 9:30", " 9:35"):
            self.assertIn(start + " bar  closed", text)          # the bars it slept through, one line each
        self.assertEqual(res["trigger"]["time"], "9:50 AM")

    def test_expires_and_until(self):
        code, res, lines, fired, clock = self.loop(live_provider(no_breakout()), "2026-10-19 14:30", every=300)
        self.assertEqual(code, 1)
        self.assertEqual(res["status"], "expired")
        self.assertEqual(fired, [])
        self.assertEqual(entry.to_ist(clock.now()).strftime("%H:%M"), "14:45")
        until = DT(2026, 10, 19, 11, 0)
        code, res, lines, fired, clock = self.loop(live_provider(no_breakout()), "2026-10-19 10:30", every=300,
                                                   until=until)
        self.assertEqual(code, 1)
        self.assertIn("--until 11:00", lines[-1])

    def test_closed_day_and_repeated_errors(self):
        code, _, lines, _, _ = self.loop(live_provider(doc()), "2026-10-17 10:00")
        self.assertEqual(code, 1)
        self.assertIn("weekend", lines[0])
        code, _, lines, _, _ = self.loop(live_provider(doc()), "2026-10-20 10:00")
        self.assertIn("Dussehra", lines[0])

        def broken(now):
            raise entry.EntryError("Yahoo did not answer")
        code, _, lines, _, _ = self.loop(broken, "2026-10-19 10:00", every=30)
        self.assertEqual(code, 1)
        self.assertIn("Stopping after 5 failed reads", lines[-1])


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.d)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)

    def test_check_write_is_the_contract_shape(self):
        code, text, _ = run(["check", "RELIANCE", "--offline", REL, "--now", "2026-10-19 09:52", "--write"])
        self.assertEqual(code, 0)
        self.assertIn("TRIGGERED 9:50 AM at Rs 1,227.80", text)
        self.assertIn("/trader-in-exit", text)
        with open(os.path.join("trader-in", "entry.json")) as fh:
            e = json.load(fh)
        want = {"created_by": "trader-in-entry", "symbol": "RELIANCE", "yahoo_symbol": "RELIANCE.NS", "exchange": "NSE",
                "setup": "orb", "side": "buy", "date": "2026-10-19",
                "status": "triggered", "time": "9:50 AM", "bar_start": "09:45", "bar_index": 6, "price": 1227.8,
                "level": 1223.4, "interval": "5m", "opening_range": {"high": 1223.4, "low": 1207.3, "minutes": 15},
                "source": "yahoo", "checked_at": "2026-10-19T04:22:00Z"}
        for k, v in want.items():
            self.assertEqual(e[k], v, k)

    def test_check_waiting_json_and_exit_codes(self):
        code, text, _ = run(["check", "RELIANCE", "--offline", REL, "--now", "2026-10-19 09:48", "--json"])
        self.assertEqual(code, 1)
        r = json.loads(text)
        self.assertEqual(r["status"], "waiting")
        self.assertNotIn("_bars", r)
        code, text, _ = run(["check", "RELIANCE", "--offline", REL, "--now", "2026-10-19 09:48", "--write", "e.json"])
        with open("e.json") as fh:
            self.assertEqual(json.load(fh)["status"], "waiting")
        self.assertIn("still forming", text)

    def test_offline_gz_folder_and_mismatch(self):
        os.mkdir("charts")
        with open(REL, "rb") as src, gzip.open(os.path.join("charts", "RELIANCE.json.gz"), "wb") as dst:
            dst.write(src.read())
        code, text, _ = run(["check", "reliance", "--offline", "charts", "--now", "2026-10-19 09:52"])
        self.assertEqual(code, 0)
        code, text, _ = run(["check", "RELIANCE.NS", "--offline", "charts", "--now", "2026-10-19 09:52"])
        self.assertEqual(code, 1)           # the folder wants RELIANCE.NS.json or RELIANCE.json: the latter is found
        code, _, err = run(["check", "TCS", "--offline", REL])
        self.assertEqual(code, 1)
        self.assertIn("holds RELIANCE.NS, not TCS.NS", err)
        code, _, err = run(["check", "RELIANCE", "--exchange", "BSE", "--offline", REL])
        self.assertIn("holds RELIANCE.NS, not RELIANCE.BO", err)

    def test_longs_only_and_flag_errors(self):
        code, _, err = run(["check", "RELIANCE", "--offline", REL, "--side", "short"])
        self.assertEqual(code, 1)
        self.assertIn("v2 plans longs only", err)
        code, _, err = run(["check", "RELIANCE", "--offline", REL, "--level", "300"])
        self.assertIn("--level is for --setup level", err)
        code, _, err = run(["check", "RELIANCE", "--offline", REL, "--setup", "level"])
        self.assertIn("needs --level", err)

    def test_config_is_read(self):
        os.mkdir("trader-in")
        with open(os.path.join("trader-in", "config.json"), "w") as fh:
            json.dump({"no_entries_after": "09:45"}, fh)
        code, text, _ = run(["check", "RELIANCE", "--offline", REL, "--now", "2026-10-19 09:52"])
        self.assertEqual(code, 1)
        self.assertIn("EXPIRED", text)
        with open(os.path.join("trader-in", "config.json"), "w") as fh:
            json.dump({"exchange": "BSE"}, fh)
        code, _, err = run(["check", "RELIANCE", "--offline", REL])
        self.assertIn("RELIANCE.BO", err)                      # the config's exchange is used
        with open(os.path.join("trader-in", "config.json"), "w") as fh:
            fh.write("{nope")
        code, _, err = run(["check", "RELIANCE", "--offline", REL])
        self.assertIn("not valid JSON", err)

    def test_watch_replays_the_file_and_writes_the_entry(self):
        code, text, _ = run(["watch", "RELIANCE", "--offline", REL, "--now", "2026-10-19 09:20", "--every", "30"])
        self.assertEqual(code, 0)
        self.assertIn("9:45 bar  closed Rs 1,227.80  TRIGGERED", text)
        with open(os.path.join("trader-in", "entry.json")) as fh:
            self.assertEqual(json.load(fh)["bar_index"], 6)
        code, text, _ = run(["watch", "RELIANCE", "--offline", REL, "--now", "2026-10-19 09:20", "--until", "09:35",
                             "--out", "x.json"])
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists("x.json"))

    def test_watchlist(self):
        os.mkdir("charts")
        shutil.copy(REL, os.path.join("charts", "RELIANCE.json"))
        shutil.copy(DEMO, os.path.join("charts", "DEMO.json"))
        os.mkdir("trader-in")
        with open(os.path.join("trader-in", "watchlist.json"), "w") as fh:
            json.dump({"created_by": "trader-in-scanner", "hits": [
                {"symbol": "RELIANCE", "setups": ["orb"]},
                {"symbol": "ZZZZ", "setups": ["orb"]}, {"symbol": "DEMO", "setups": ["orb"]}]}, fh)
        code, text, _ = run(["watchlist", "--offline", "charts", "--now", "2026-10-19 09:52"])
        self.assertEqual(code, 0)
        rows = text.splitlines()
        self.assertTrue(rows[1].startswith("RELIANCE      triggered  9:50 AM   Rs 1,227.80   Rs 1,223.40"), rows[1])
        self.assertIn("ZZZZ          error: no offline file", rows[2])
        self.assertIn("DEMO          error: DEMO has 1m bars", rows[3])
        self.assertIn("1 of 3 triggered", text)
        code, text, _ = run(["watchlist", "--offline", "charts", "--now", "2026-10-19 09:48", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(text)[0]["result"]["status"], "waiting")
        code, _, err = run(["watchlist", "--watchlist", "missing.json"])
        self.assertIn("run /trader-in-scanner first", err)


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(ROOT, "trader-in-entry", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("---\nname: trader-in-entry\n"))
        self.assertGreater(len(text.splitlines()), 60)
        safety = text[text.index("## Safety"):]            # the pack's shared safety block
        for must in ("not financial advice", "Paper trading by default", "Always allow", "never in the chat"):
            self.assertIn(must, safety)
        low = " ".join(text.lower().split())
        for must in ("bar by bar", "can lag", "day trading loses most people money", "/trader-in-exit", "longs only",
                     "in the background", "/loop", "nothing was placed", "9:50 am", "rs 1,227.80", "bar 6", "14:45",
                     "09:15", "ist"):
            self.assertIn(must, low)
        for never in ("\u2014", "tick " + "by tick", "real " + "time", "pro" + "fit", "nyse", "new york"):
            self.assertNotIn(never, low)


if __name__ == "__main__":
    unittest.main()
