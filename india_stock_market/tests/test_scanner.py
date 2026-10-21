"""Tests for trader-in-scanner (india/trader-in-scanner/scan.py). Offline.

Fixtures under india/tests/fixtures/trader-in-scanner/ are REAL Yahoo / NSE files fetched on
2026-10-21 (a Wednesday; Tue 2026-10-20 was Dussehra, an NSE holiday), except where a test says
SYNTHETIC:
  wall5m-2026-10-21.json.gz   54 real v8 5-minute charts (range=5d) of the Nifty 50 plus a few others;
                              ZOMATO.NS is a real "No data found" answer (the symbol is ETERNAL now)
  daily-spark-2026-10-21.json  a real 3-month, 1-day spark answer for 17 symbols (asked 20: Yahoo
                              silently dropped TATAMOTORS, ZOMATO and the made-up ZZZZQX)
  spark-5m-2026-10-21.json     a real 1-day, 5-minute spark answer for the same symbols
  nsedir/EQUITY_L.csv          the real NSE EQUITY_L.csv of 2026-10-21 TRIMMED from 2,608 rows to 21
                              (header kept byte for byte, including its leading spaces)
  nsedir/ind_nifty50list.csv, ind_nifty100list.csv   the real lists, whole
Both spark files were fetched at about 17:00 IST, after the close, so tests replay the session with a
pinned clock (--now / --at).
"""

import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX

scan = load("trader-in-scanner", "scan")

SDIR = os.path.join(FIX, "trader-in-scanner")
WALL = os.path.join(SDIR, "wall5m-2026-10-21.json.gz")
DAILY = os.path.join(SDIR, "daily-spark-2026-10-21.json")
SPARK5 = os.path.join(SDIR, "spark-5m-2026-10-21.json")
NSEDIR = os.path.join(SDIR, "nsedir")
DT = datetime.datetime
D = datetime.date
UNTIL = datetime.time(14, 45)


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = scan.main(argv)
    return code, out.getvalue(), err.getvalue()


def ts(ist_text):
    """IST wall-clock text -> unix seconds (through the tool's own IST rule)."""
    utc = scan.ist_to_utc(DT.strptime(ist_text, "%Y-%m-%d %H:%M:%S" if ist_text.count(":") == 2
                                      else "%Y-%m-%d %H:%M"))
    return int((utc - DT(1970, 1, 1)).total_seconds())


def bars_series(day, closes, highs=None, lows=None, start="09:15", extra=None):
    """SYNTHETIC v8-like series of 5-min bars from `start` on `day` (YYYY-MM-DD)."""
    t0 = DT.strptime(day + " " + start, "%Y-%m-%d %H:%M")
    t = [ts((t0 + datetime.timedelta(minutes=5 * i)).strftime("%Y-%m-%d %H:%M")) for i in range(len(closes))]
    s = {"t": t, "c": list(closes), "h": list(highs or [c + 0.1 if c is not None else None for c in closes]),
         "l": list(lows or [c - 0.1 if c is not None else None for c in closes]), "o": None,
         "v": [1000] * len(closes), "meta": {}}
    for when, c in (extra or []):
        s["t"].append(ts(when))
        for k in ("c", "h", "l"):
            s[k].append(c)
        s["v"].append(10)
    return s


class Universe(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(NSEDIR, "EQUITY_L.csv"), encoding="utf-8") as fh:
            self.text = fh.read()
        self.kept, self.counts = scan.build_universe(self.text)
        self.rows = {r["SYMBOL"]: r for r in scan.parse_equity_csv(self.text)}

    def test_the_kept_list(self):
        syms = [s for s, _ in self.kept]
        self.assertEqual(syms, ["BAJAJ-AUTO", "ETERNAL", "HDFCBANK", "ICICIBANK", "IDEA", "INFY", "IRCTC", "ITC",
                                "LT", "M&M", "RELIANCE", "SBIN", "SUZLON", "TCS", "TMPV", "YESBANK"])
        self.assertEqual(self.counts["rows"], 21)
        self.assertEqual(self.counts["BE series (trade-to-trade, no intraday)"], 3)
        self.assertEqual(self.counts["series BZ"], 2)
        self.assertEqual(dict(self.kept)["M&M"], "Mahindra & Mahindra Limited")

    def test_include_be(self):
        kept, counts = scan.build_universe(self.text, include_be=True)
        self.assertEqual(len(kept), 19)
        self.assertIn("3IINFOLTD", [s for s, _ in kept])
        self.assertNotIn("AGSTRA", [s for s, _ in kept])   # BZ never

    def test_one_case_per_rule(self):
        self.assertEqual(scan.classify(self.rows["RELIANCE"]), "keep")
        self.assertEqual(scan.classify(self.rows["M&M"]), "keep")            # & is part of the symbol
        self.assertEqual(scan.classify(self.rows["BAJAJ-AUTO"]), "keep")     # so is -
        self.assertEqual(scan.classify(self.rows["AARNAV"]), "BE series (trade-to-trade, no intraday)")
        self.assertEqual(scan.classify(self.rows["AGSTRA"]), "series BZ")
        self.assertEqual(scan.classify({"SYMBOL": "BAD SYM", "SERIES": "EQ"}), "not a plain symbol")
        self.assertEqual(scan.classify({"SYMBOL": "X", "SERIES": "SM"}), "series SM")

    def test_header_with_leading_spaces_is_trimmed(self):
        self.assertTrue(self.text.splitlines()[0].startswith("SYMBOL,NAME OF COMPANY, SERIES,"))
        self.assertIn("SERIES", self.rows["TCS"])

    def test_nifty_list(self):
        with open(os.path.join(NSEDIR, "ind_nifty50list.csv"), encoding="utf-8") as fh:
            kept, counts = scan.build_universe(fh.read())
        self.assertEqual(len(kept), 50)
        self.assertIn(("M&M", "Mahindra & Mahindra Ltd."), kept)

    def test_not_a_symbol_file(self):
        with self.assertRaises(scan.ScanError):
            scan.parse_equity_csv("<html>Access Denied</html>")
        with self.assertRaises(scan.ScanError):
            scan.parse_equity_csv("a,b,c\n1,2,3\n")


class Time(unittest.TestCase):
    def test_ist_and_clock(self):
        # the first 5-minute bar of the fixture: Wed 2026-10-14 09:15 IST
        self.assertEqual(scan.ts_to_ist(1791949500), DT(2026, 10, 14, 9, 15))
        self.assertEqual(scan.parse_now("2026-10-21 10:15"), DT(2026, 10, 21, 4, 45))
        self.assertEqual(scan.parse_now("2026-10-21T04:45:00Z"), DT(2026, 10, 21, 4, 45))
        self.assertEqual(scan.parse_now("2026-10-21T10:15:00+05:30"), DT(2026, 10, 21, 4, 45))
        self.assertEqual(scan.to_ist(DT(2026, 1, 15, 15, 0)), DT(2026, 1, 15, 20, 30))   # no daylight saving
        self.assertEqual(scan.to_ist(DT(2026, 7, 15, 15, 0)), DT(2026, 7, 15, 20, 30))
        self.assertEqual(scan.ist_to_utc(DT(2026, 10, 21, 9, 15)), DT(2026, 10, 21, 3, 45))
        self.assertEqual(scan.clock_label(DT(2026, 10, 21, 10, 15)), "10:15")
        self.assertEqual(scan.clock_label(datetime.time(15, 5)), "15:05")
        with self.assertRaises(scan.ScanError):
            scan.parse_now("tomorrow")
        with self.assertRaises(scan.ScanError):
            scan.parse_hhmm("25:00")

    def test_indian_digit_grouping(self):
        self.assertEqual(scan.indian(1234567.0), "12,34,567.00")
        self.assertEqual(scan.indian(2913.44), "2,913.44")
        self.assertEqual(scan.indian(999.5), "999.50")
        self.assertEqual(scan.indian(100000), "1,00,000.00")
        self.assertEqual(scan.indian(200000, 0), "2,00,000")
        self.assertEqual(scan.indian(-1234.5), "-1,234.50")
        self.assertEqual(scan.money(2913.44), "Rs 2,913.44")

    def test_holidays_and_weekends(self):
        self.assertEqual(scan.trading_day(D(2026, 10, 20)), (False, "NSE holiday: Dussehra"))
        self.assertEqual(scan.trading_day(D(2026, 10, 17)), (False, "weekend"))
        self.assertEqual(scan.trading_day(D(2026, 10, 21)), (True, ""))
        self.assertFalse(scan.trading_day(D(2026, 1, 26))[0])
        self.assertFalse(scan.trading_day(D(2026, 12, 25))[0])
        self.assertFalse(scan.trading_day(D(2027, 1, 26))[0])
        # Diwali Laxmi Pujan 2026 (a Sunday): Muhurat trading only, not a normal session
        ok, why = scan.trading_day(D(2026, 11, 8))
        self.assertFalse(ok)
        self.assertIn("Muhurat", why)
        self.assertIsNone(scan.session(D(2026, 11, 8)))
        self.assertEqual(scan.session(D(2026, 10, 21)), (datetime.time(9, 15), datetime.time(15, 30)))

    def test_holiday_override_file(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "holidays.json")
            with open(p, "w") as fh:
                json.dump({"2027-03-22": "Holi (from the NSE circular)"}, fh)
            table = scan.load_holidays(p)
            self.assertEqual(table["2027-03-22"], "Holi (from the NSE circular)")
            self.assertIn("2026-10-20", table)                       # the built-in table is kept
            self.assertEqual(scan.load_holidays(os.path.join(d, "none.json")), scan.NSE_HOLIDAYS)
            with open(p, "w") as fh:
                fh.write("{nope")
            with self.assertRaises(scan.ScanError):
                scan.load_holidays(p)
        finally:
            shutil.rmtree(d)


class Spark(unittest.TestCase):
    def test_a_real_spark_answer(self):
        with open(DAILY, encoding="utf-8") as fh:
            text = fh.read()
        asked = ["RELIANCE", "TCS", "M&M", "TATAMOTORS", "ZZZZQX"]
        wanted = {scan.to_yahoo(s): s for s in asked}
        data = scan.parse_spark(text, wanted)
        self.assertEqual(len(data), 17)            # 20 asked; Yahoo silently drops 3 symbols
        self.assertNotIn("ZZZZQX", data)
        self.assertNotIn("ZOMATO", data)
        self.assertIn("M&M", data)                 # M&M.NS comes back as ours
        self.assertIn("BAJAJ-AUTO", data)
        t = data["TCS"]
        self.assertEqual(len(t["t"]), 63)
        self.assertIsNone(t["h"])                  # spark is closes only
        self.assertEqual(t["c"][-1], 2529.0)
        self.assertEqual(t["meta"]["regularMarketVolume"], 5703350)
        self.assertEqual(t["meta"]["currency"], "INR")
        self.assertEqual(data["IDEA"]["meta"]["regularMarketPrice"], 11.64)
        closes = scan.daily_closes(t, scan.parse_now("2026-10-21 09:00"))
        # Tue Oct 20 was Dussehra: no bar, and today's bar (still to trade) is dropped
        self.assertEqual(closes[-1][0], D(2026, 10, 19))
        self.assertNotIn(D(2026, 10, 20), [d for d, _ in closes])
        closes = scan.daily_closes(t, scan.parse_now("2026-10-21 15:29"))
        self.assertEqual(closes[-1][0], D(2026, 10, 19))      # in progress at 15:29
        closes = scan.daily_closes(t, scan.parse_now("2026-10-21 15:30"))
        self.assertEqual(closes[-1], (D(2026, 10, 21), 2529.0))

    def test_spark_errors(self):
        too_many = '{"spark":{"result":null,"error":{"code":"Bad Request",' \
                   '"description":"Number of symbols needs to be less than or equal to 20"}}}'
        with self.assertRaises(scan.ScanError) as cm:
            scan.parse_spark(too_many)
        self.assertIn("less than or equal to 20", str(cm.exception))
        self.assertEqual(scan.parse_spark('{"spark":{"result":[],"error":null}}'), {})
        with self.assertRaises(scan.ScanError):
            scan.parse_spark('{"chart":{}}')

    def test_urls_and_suffixes(self):
        self.assertEqual(scan.spark_path(["M&M", "tcs"], "3mo", "1d"),
                         "/v7/finance/spark?symbols=M%26M.NS,TCS.NS&range=3mo&interval=1d")
        self.assertEqual(scan.chart_path("BAJAJ-AUTO", "1d", "5m"),
                         "/v8/finance/chart/BAJAJ-AUTO.NS?range=1d&interval=5m")
        self.assertEqual(scan.chart_path("M&M", "5d", "5m"), "/v8/finance/chart/M%26M.NS?range=5d&interval=5m")
        self.assertEqual(scan.chart_path("^NSEI", "1d", "5m"), "/v8/finance/chart/^NSEI?range=1d&interval=5m")
        self.assertEqual(scan.chart_path("RELIANCE.NS", "1d", "5m"), "/v8/finance/chart/RELIANCE.NS?range=1d&interval=5m")
        self.assertEqual((scan.bare("reliance.ns"), scan.bare("TCS.BO"), scan.bare("M&M")), ("RELIANCE", "TCS", "M&M"))
        old = scan.SUFFIX
        try:
            scan.SUFFIX = ".BO"
            self.assertEqual(scan.to_yahoo("reliance"), "RELIANCE.BO")
        finally:
            scan.SUFFIX = old

    def test_exchange_choice(self):
        old = scan.SUFFIX

        class A(object):
            exchange = None
        try:
            self.assertEqual(scan.set_exchange(A(), {}), "NSE")
            self.assertEqual(scan.SUFFIX, ".NS")
            self.assertEqual(scan.set_exchange(A(), {"exchange": "bse"}), "BSE")
            self.assertEqual(scan.SUFFIX, ".BO")
            with self.assertRaises(scan.ScanError):
                scan.set_exchange(A(), {"exchange": "NYSE"})
        finally:
            scan.SUFFIX = old


class Network(unittest.TestCase):
    """429s, 5xx, TLS trouble and NSE blocks without the network."""

    def setUp(self):
        self.calls, self.sleeps = [], []
        self._get, self._sleep = scan.http_get, scan.SLEEP
        scan.SLEEP = self.sleeps.append
        with open(DAILY, encoding="utf-8") as fh:
            self.body = fh.read()

    def tearDown(self):
        scan.http_get, scan.SLEEP = self._get, self._sleep

    def answers(self, codes):
        codes = list(codes)

        def fake(url, timeout=20, referer=None):
            self.calls.append(url.split("/v")[0])
            code = codes.pop(0) if codes else 200
            if code != 200:
                raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b""))
            return self.body
        scan.http_get = fake

    def test_429_falls_back_then_waits_once(self):
        self.answers([429, 429, 200])
        text = scan.yahoo_get("/v7/finance/spark?symbols=TCS.NS&range=3mo&interval=1d")
        self.assertEqual(text, self.body)
        self.assertEqual(self.calls, ["https://query2.finance.yahoo.com", "https://query1.finance.yahoo.com",
                                      "https://query2.finance.yahoo.com"])
        self.assertEqual(self.sleeps, [scan.BACKOFF])

    def test_5xx_goes_to_query1_without_waiting(self):
        self.answers([503, 200])
        scan.yahoo_get("/v8/finance/chart/TCS.NS?range=1d&interval=5m")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sleeps, [])

    def test_429_for_good_is_reported_as_partial(self):
        self.answers([200] + [429] * 10)
        with open(DAILY, encoding="utf-8") as fh:
            have = list(scan.parse_spark(fh.read()))
        syms = have + ["ZOMATO", "TATAMOTORS", "ZZZZQX"] + ["X%02d" % i for i in range(20)]
        data, failed = scan.fetch_spark(syms, "3mo", "1d", 0.3)
        self.assertEqual(len(data), 17)
        self.assertEqual(failed["ZZZZQX"], "no data from Yahoo")
        self.assertEqual(len(failed), 23)
        self.assertIn("HTTP 429", failed["X00"])
        self.assertEqual(self.sleeps, [0.3, scan.BACKOFF])  # a pause between batches, one backoff
        hits, counts, _ = scan.scan_daily(data, syms, scan.parse_now("2026-10-21 09:00"), 50, 200000)
        self.assertEqual(counts["requested"], 40)
        self.assertEqual(counts["fetched"], 17)

    def test_a_404_is_final(self):
        self.answers([404])
        with self.assertRaises(scan.ScanError):
            scan.yahoo_get("/v8/finance/chart/NOPE.NS?range=1d&interval=5m")
        self.assertEqual(len(self.calls), 1)

    def test_missing_tls_certificates_get_a_plain_hint(self):
        def fake(url, timeout=20, referer=None):
            raise urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
        scan.http_get = fake
        with self.assertRaises(scan.ScanError) as cm:
            scan.yahoo_get("/v8/finance/chart/TCS.NS?range=1d&interval=5m")
        self.assertIn("SSL_CERT_FILE", str(cm.exception))

    def test_nse_block_is_one_plain_line(self):
        seen = {}

        def fake(url, timeout=20, referer=None):
            seen["referer"] = referer
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, io.BytesIO(b""))
        scan.http_get = fake
        d = tempfile.mkdtemp()
        try:
            code, _, err = run(["universe", "--out", os.path.join(d, "u.txt")])
        finally:
            shutil.rmtree(d)
        self.assertEqual(code, 1)
        self.assertEqual(seen["referer"], "https://www.nseindia.com/")
        self.assertIn("NSE answered HTTP 403 for EQUITY_L.csv", err)
        self.assertIn("--offline", err)
        self.assertNotIn("Traceback", err)


class Daily(unittest.TestCase):
    # Closes through Mon Oct 19 2026 (Oct 20 was Dussehra, today's bar is still to trade at 09:00).
    # Hand-checked from the closes:
    #   SBIN     962.60 closed under its 20-day average 966.02, then 973.70 closed over the new one 964.90
    #   YESBANK  RSI 20.4 (closes 18.12, 17.50, 16.88 at the end of a long slide)
    EXPECT = {"SBIN": ["reclaim_ma20"], "YESBANK": ["oversold"]}
    # After the close on Oct 21 the day's bar counts: INFY and TCS closed above their previous 20 closes;
    # IDEA (RSI 28.8) and YESBANK (RSI 19.1) are oversold.
    EXPECT_AFTER_CLOSE = {"INFY": ["breakout_20d"], "TCS": ["breakout_20d"], "IDEA": ["oversold"],
                          "YESBANK": ["oversold"]}

    def setUp(self):
        self.data, self.errors = scan.load_offline(DAILY)
        self.syms = sorted(self.data)

    def test_setups_before_the_open(self):
        self.assertEqual(len(self.syms), 17)
        hits, counts, last = scan.scan_daily(self.data, self.syms, scan.parse_now("2026-10-21 09:00"), 0, 0)
        self.assertEqual({h["symbol"]: h["setups"] for h in hits}, self.EXPECT)
        self.assertEqual(last, D(2026, 10, 19))
        self.assertEqual(counts, {"requested": 17, "fetched": 17, "illiquid": 0, "short": 0, "scanned": 17,
                                  "hits": 2})
        sbin = [h for h in hits if h["symbol"] == "SBIN"][0]
        self.assertEqual((sbin["price"], sbin["rsi"], sbin["close_date"]), (973.7, 49.5, "2026-10-19"))
        # most rupees traded first: YESBANK 16.88 x 207m = Rs 349 crore, SBIN 973.7 x 10.2m = Rs 998 crore
        self.assertEqual([h["symbol"] for h in hits], ["SBIN", "YESBANK"])

    def test_after_the_close_todays_bar_counts(self):
        hits, _, last = scan.scan_daily(self.data, self.syms, scan.parse_now("2026-10-21 16:00"), 0, 0)
        self.assertEqual({h["symbol"]: h["setups"] for h in hits}, self.EXPECT_AFTER_CLOSE)
        self.assertEqual(last, D(2026, 10, 21))

    def test_the_in_progress_bar_is_dropped(self):
        before = scan.scan_daily(self.data, self.syms, scan.parse_now("2026-10-21 09:00"), 0, 0)
        during = scan.scan_daily(self.data, self.syms, scan.parse_now("2026-10-21 10:50"), 0, 0)
        self.assertEqual(before, during)
        bars = scan.daily_closes(self.data["TCS"], scan.parse_now("2026-10-21 15:29"))
        self.assertEqual(bars[-1][0], D(2026, 10, 19))
        bars = scan.daily_closes(self.data["TCS"], scan.parse_now("2026-10-21 15:30"))
        self.assertEqual(bars[-1], (D(2026, 10, 21), 2529.0))

    def test_liquidity_filter(self):
        hits, counts, _ = scan.scan_daily(self.data, self.syms, scan.parse_now("2026-10-21 09:00"), 50, 200000)
        self.assertEqual([h["symbol"] for h in hits], ["SBIN"])
        # IDEA Rs 11.64, SUZLON Rs 39.40, YESBANK Rs 16.41 under Rs 50; BAJAJ-AUTO 151,166 shares under 2 lakh
        self.assertEqual(counts["illiquid"], 4)
        self.assertEqual(counts["scanned"], 13)

    def test_traded_value_floor_in_crore(self):
        # price x volume of at least Rs 1,000 crore (1e10): HDFCBANK, ICICIBANK, INFY, RELIANCE, TCS, BHARTIARTL
        # (SBIN is Rs 987 crore, just under)
        hits, counts, _ = scan.scan_daily(self.data, self.syms, scan.parse_now("2026-10-21 09:00"), 0, 0, 1000)
        self.assertEqual(counts["scanned"], 6)
        self.assertEqual(counts["illiquid"], 11)
        _, counts, _ = scan.scan_daily(self.data, self.syms, scan.parse_now("2026-10-21 09:00"), 0, 0, 0)
        self.assertEqual(counts["scanned"], 17)

    def test_short_and_empty_charts(self):
        s = {"t": [ts("2026-10-%02d 09:15" % d) for d in range(1, 11)], "c": [100.0] * 10,
             "meta": {"regularMarketPrice": 100, "regularMarketVolume": 5000000}}
        hits, counts, last = scan.scan_daily({"X": s, "E": {"t": [], "c": [], "meta": {}}}, ["X", "E", "GONE"],
                                             scan.parse_now("2026-10-21 09:00"), 50, 200000)
        self.assertEqual(hits, [])
        self.assertEqual((counts["fetched"], counts["short"], counts["illiquid"], counts["scanned"]), (2, 1, 1, 0))
        self.assertIsNone(last)

    def test_rsi_matches_wilder(self):
        self.assertIsNone(scan.rsi([1.0] * 10))
        self.assertEqual(scan.rsi([float(x) for x in range(1, 40)]), 100.0)
        closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61,
                  46.28, 46.28]
        self.assertAlmostEqual(scan.rsi(closes), 70.46, places=1)  # Wilder's textbook example


class Orb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data, cls.errors = scan.load_offline(WALL)
        cls.syms = sorted(set(cls.data) | set(cls.errors))

    def scan_at(self, now, min_price=0, syms=None, or_minutes=15):
        day, cutoff = scan.orb_window(scan.parse_now(now), None, or_minutes, UNTIL)
        return scan.scan_orb(self.data, syms or self.syms, day, cutoff, or_minutes, min_price, 0)

    def test_the_scan_at_1015(self):
        hits, counts, failed = self.scan_at("2026-10-21 10:15")
        self.assertEqual(len(self.syms), 55)
        self.assertEqual(self.errors, {"ZOMATO": "no data for ZOMATO: No data found, symbol may be delisted"})
        self.assertEqual(counts["scanned"], 54)
        self.assertEqual(counts["candidates"], 34)
        self.assertEqual(len(hits), 11)
        hdfc = [h for h in hits if h["symbol"] == "HDFCBANK"][0]
        self.assertEqual(hdfc, {"symbol": "HDFCBANK", "setups": ["orb"], "price": 715.1, "at": "09:35",
                                "bar_start": "09:30", "bar_index": 3, "or_high": 713.05, "or_low": 709.75,
                                "pct_over": 0.29})
        self.assertEqual(hits[0]["symbol"], "ASIANPAINT")    # sorted by time, then symbol
        self.assertEqual([h["at"] for h in hits], sorted(h["at"] for h in hits))
        self.assertEqual(hits[-1]["symbol"], "TECHM")        # the last to break out: 09:50
        self.assertEqual(hits[-1]["at"], "09:50")
        hul = [h for h in hits if h["symbol"] == "HINDUNILVR"][0]
        self.assertEqual((hul["price"], hul["or_high"], hul["pct_over"]), (1868.1, 1867.9, 0.01))

    def test_hdfcbank_by_hand_from_the_raw_chart(self):
        """Recompute one hit from the raw Yahoo JSON, without the tool's own parsing or time code."""
        import gzip
        with gzip.open(WALL, "rt", encoding="utf-8") as fh:
            res = json.load(fh)["HDFCBANK.NS"]["chart"]["result"][0]
        off = res["meta"]["gmtoffset"]
        self.assertEqual(off, 19800)                         # IST = UTC+5:30
        q = res["indicators"]["quote"][0]
        rows = []
        for i, t in enumerate(res["timestamp"]):
            ist = datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=t + off)
            if ist.date() == D(2026, 10, 21):
                rows.append((ist.strftime("%H:%M"), q["high"][i], q["low"][i], q["close"][i]))
        self.assertEqual([r[0] for r in rows[:5]], ["09:15", "09:20", "09:25", "09:30", "09:35"])
        rng = rows[:3]                                       # 09:15, 09:20, 09:25 = the first 15 minutes
        self.assertEqual(round(max(r[1] for r in rng), 2), 713.05)
        self.assertEqual(round(min(r[2] for r in rng), 2), 709.75)
        first = next(r for r in rows[3:] if r[3] > 713.05)
        self.assertEqual((first[0], round(first[3], 2)), ("09:30", 715.1))   # the 09:30 bar closes at 09:35

    def test_price_floor(self):
        hits, counts, _ = self.scan_at("2026-10-21 10:15", min_price=50)
        self.assertEqual(counts["illiquid"], 3)              # three of the 54 trade under Rs 50
        self.assertEqual(counts["scanned"], 51)
        self.assertEqual(len(hits), 11)

    def test_in_progress_bar_and_no_breakout_yet(self):
        hits, _, _ = self.scan_at("2026-10-21 09:49", syms=["TECHM"])
        self.assertEqual(hits, [])                           # the 09:45 bar is not done until 09:50
        hits, _, _ = self.scan_at("2026-10-21 09:50", syms=["TECHM"])
        self.assertEqual(hits[0]["at"], "09:50")

    def test_the_live_tick_is_dropped(self):
        """SYNTHETIC: a chart whose last point is a live tick off the 5-minute grid, like Yahoo's."""
        s = bars_series("2026-10-21", [100] * 17, extra=[("2026-10-21 10:38:07", 101.0)])
        self.assertEqual(scan.ts_to_ist(s["t"][-1]), DT(2026, 10, 21, 10, 38, 7))
        bars = scan.session_bars(s, D(2026, 10, 21), DT(2026, 10, 21, 10, 40))
        self.assertEqual(len(bars), 17)                      # 09:15 to 10:35, the tick dropped
        self.assertTrue(scan.usable(bars, D(2026, 10, 21), DT(2026, 10, 21, 10, 40), 3))
        # a real chart: the tick (if any) never becomes a bar; every bar start is on the grid
        for sym in ("TCS", "HDFCBANK"):
            for b in scan.session_bars(self.data[sym], D(2026, 10, 21), DT(2026, 10, 21, 15, 30)):
                self.assertEqual((b["start"].minute % 5, b["start"].second), (0, 0))

    def test_a_full_real_day_and_a_yahoo_gap(self):
        day, end = D(2026, 10, 21), DT(2026, 10, 21, 15, 30)
        full = scan.session_bars(self.data["IRCTC"], day, end)
        self.assertEqual(len(full), 75)                      # 09:15 ... 15:25, 75 five-minute bars
        self.assertEqual((full[0]["start"].strftime("%H:%M"), full[-1]["start"].strftime("%H:%M")), ("09:15", "15:25"))
        self.assertTrue(scan.usable(full, day, end, 3))
        # most real charts of the day have a null close at 15:20 (a Yahoo gap): dropped, and the
        # chart is then not usable for a replay through the close, but fine for the morning
        gap = scan.session_bars(self.data["HDFCBANK"], day, end)
        self.assertEqual(len(gap), 74)
        self.assertNotIn("15:20", [b["start"].strftime("%H:%M") for b in gap])
        self.assertFalse(scan.usable(gap, day, end, 3))
        morning = scan.session_bars(self.data["HDFCBANK"], day, DT(2026, 10, 21, 10, 15))
        self.assertTrue(scan.usable(morning, day, DT(2026, 10, 21, 10, 15), 3))
        self.assertEqual(len(morning), 12)                   # 09:15 ... 10:10

    def test_stage_one_is_a_necessary_condition(self):
        day, cut = D(2026, 10, 21), DT(2026, 10, 21, 10, 15)
        for sym, s in self.data.items():
            bars = scan.session_bars(s, day, cut)
            if scan.usable(bars, day, cut, 3) and scan.orb_hit(bars, 3):
                self.assertTrue(scan.orb_candidate(bars, 3), sym)

    def test_confirm_uses_the_v8_highs(self):
        spark_like = {k: dict(v, h=None, l=None) for k, v in self.data.items()}  # closes only, like spark
        asked = []

        def confirm(sym):
            asked.append(sym)
            return self.data[sym]
        hits, counts, failed = scan.scan_orb(spark_like, self.syms, D(2026, 10, 21), DT(2026, 10, 21, 10, 15), 15,
                                             0, 0, confirm)
        self.assertEqual(len(hits), 11)
        self.assertEqual(counts["candidates"], len(asked))
        self.assertEqual(len(asked), 34)
        self.assertLess(len(asked), 54)                      # stage 1 skipped 20 charts

        def broken(sym):
            raise scan.ScanError("Yahoo answered HTTP 429 for /v8/finance/chart/%s.NS" % sym)
        hits, counts, failed = scan.scan_orb(spark_like, ["HDFCBANK", "ITC"], D(2026, 10, 21),
                                             DT(2026, 10, 21, 10, 15), 15, 0, 0, broken)
        self.assertEqual(hits, [])
        self.assertIn("429", failed["HDFCBANK"])

    def test_a_missing_bar_makes_a_chart_unusable(self):
        s = bars_series("2026-10-22", [10, 10.2, 10.1, None, 10.5, 10.6, 10.7, 10.8, 10.9])   # SYNTHETIC
        bars = scan.session_bars(s, D(2026, 10, 22), DT(2026, 10, 22, 10, 0))
        self.assertFalse(scan.usable(bars, D(2026, 10, 22), DT(2026, 10, 22, 10, 0), 3))

    def test_a_30_minute_range_and_the_close(self):
        """SYNTHETIC bars on Fri 2026-11-27 (a normal session): a 30-minute range is six bars."""
        closes = [100, 101, 100.5, 100.8, 101.2, 100.9, 101.5] + [101.0] * 40
        s = bars_series("2026-11-27", closes, highs=[c + 0.2 for c in closes])
        hits, counts, _ = scan.scan_orb({"X": s}, ["X"], D(2026, 11, 27), DT(2026, 11, 27, 12, 0), 30, 0, 0)
        self.assertEqual(counts["scanned"], 1)
        self.assertEqual(hits[0]["at"], "09:50")             # range 09:15 to 09:45 (high 101.4), 09:45 bar 101.5
        self.assertEqual(hits[0]["or_high"], 101.4)
        self.assertEqual(hits[0]["bar_start"], "09:45")
        # a full-length day: the 15:30 print is not a session bar
        full = bars_series("2026-11-27", [100.0] * 76)
        bars = scan.session_bars(full, D(2026, 11, 27), DT(2026, 11, 27, 16, 0))
        self.assertEqual(len(bars), 75)
        with self.assertRaises(scan.ScanError) as cm:
            scan.orb_window(scan.parse_now("2026-11-27 15:40"), None, 15, None)
        self.assertIn("closed at 15:30", str(cm.exception))

    def test_window_messages(self):
        def msg(now, at=None, until=UNTIL):
            with self.assertRaises(scan.ScanError) as cm:
                scan.orb_window(scan.parse_now(now), at, 15, until)
            return str(cm.exception)
        self.assertIn("weekend", msg("2026-10-17 10:15"))
        self.assertIn("Dussehra", msg("2026-10-20 10:15"))
        self.assertIn("Run orb again after 09:35", msg("2026-10-21 09:25"))
        self.assertIn("Run orb again after 09:35", msg("2026-10-21 09:32"))
        self.assertIn("expired", msg("2026-10-21 14:50"))
        self.assertIn("expired", msg("2026-10-21 11:30", until=datetime.time(11, 0)))
        self.assertIn("closed at 15:30", msg("2026-10-21 16:30"))
        self.assertIn("later than now", msg("2026-10-21 10:00", at=datetime.time(10, 15)))
        self.assertIn("after the 15:30 close", msg("2026-10-21 17:00", at=datetime.time(16, 30)))
        self.assertEqual(scan.orb_window(scan.parse_now("2026-10-21 16:30"), datetime.time(10, 15), 15, UNTIL),
                         (D(2026, 10, 21), DT(2026, 10, 21, 10, 15)))
        self.assertEqual(scan.orb_window(scan.parse_now("2026-10-21 09:35"), None, 15, UNTIL)[1],
                         DT(2026, 10, 21, 9, 35))
        with self.assertRaises(scan.ScanError):
            scan.orb_window(scan.parse_now("2026-10-21 10:15"), None, 7, UNTIL)


class RealSparkFiveMinute(unittest.TestCase):
    """The real 1-day 5-minute spark answer (stage 1) and the v8 charts (stage 2), replayed at 10:15 IST."""

    def setUp(self):
        with open(SPARK5, encoding="utf-8") as fh:
            self.spark = scan.parse_spark(fh.read())
        self.wall, _ = scan.load_offline(WALL)
        self.now = scan.parse_now("2026-10-21 10:15")

    def test_spark_is_closes_only_and_has_the_symbols(self):
        self.assertEqual(len(self.spark), 17)
        self.assertIn("M&M", self.spark)
        self.assertIsNone(self.spark["TCS"]["h"])
        self.assertEqual(self.spark["TCS"]["meta"]["exchangeTimezoneName"], "Asia/Kolkata")

    def test_stage_two_confirms_with_highs(self):
        day, cut = scan.orb_window(self.now, None, 15, UNTIL)
        hits, counts, failed = scan.scan_orb(self.spark, sorted(self.spark), day, cut, 15, 0, 0,
                                             lambda s: self.wall[s])
        # one of the 17 spark charts has a missing bar (a thin stock); the three breakouts are all large banks
        self.assertEqual((counts["fetched"], counts["unusable"], counts["scanned"]), (17, 1, 16))
        self.assertEqual([(h["symbol"], h["at"]) for h in hits],
                         [("BHARTIARTL", "09:35"), ("HDFCBANK", "09:35"), ("ICICIBANK", "09:35")])
        self.assertEqual(failed, {})

    def test_stage_two_cap_takes_the_most_traded(self):
        spark_like = {k: dict(v, h=None, l=None) for k, v in self.wall.items()}
        asked = []

        def confirm(sym):
            asked.append(sym)
            return self.wall[sym]
        day, cut = D(2026, 10, 21), DT(2026, 10, 21, 10, 15)
        syms = sorted(self.wall)
        hits, counts, _ = scan.scan_orb(spark_like, syms, day, cut, 15, 0, 0, confirm, max_confirm=10)
        self.assertEqual((counts["confirmed"], counts["unconfirmed"]), (10, counts["candidates"] - 10))
        self.assertEqual(counts["candidates"], 34)
        # price x volume so far, largest first (regression of the order computed from the real charts)
        self.assertEqual(asked, ["BHARTIARTL", "RELIANCE", "BAJFINANCE", "TCS", "ICICIBANK", "HDFCBANK", "TECHM",
                                 "SBIN", "HCLTECH", "ETERNAL"])
        self.assertEqual(len(hits), 4)
        hits_all, _, _ = scan.scan_orb(spark_like, syms, day, cut, 15, 0, 0, confirm, max_confirm=0)
        self.assertEqual(len(hits_all), 11)
        for h in hits:
            self.assertIn(h, hits_all)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.t = os.path.join(self.d, "trader-in")
        self.wl = os.path.join(self.t, "watchlist.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def read(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def test_universe_daily_orb_end_to_end(self):
        uni = os.path.join(self.t, "universe.txt")
        code, text, _ = run(["universe", "--offline", NSEDIR, "--out", uni])
        self.assertEqual(code, 0)
        self.assertIn("Kept 16 NSE equities (series EQ)", text)
        self.assertIn("Dropped: 3 BE series (trade-to-trade, no intraday), 2 series BZ.", text)
        with open(uni, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertEqual(len(lines), 16)
        self.assertIn("M&M|Mahindra & Mahindra Limited", lines)
        code, text, _ = run(["universe", "--offline", NSEDIR, "--index", "nifty50", "--out", uni])
        self.assertIn("Kept 50 NSE equities", text)
        code, _, err = run(["universe", "--offline", NSEDIR, "--index", "nifty999", "--out", uni])
        self.assertEqual(code, 1)
        self.assertIn("--index wants one of", err)
        code, _, err = run(["universe", "--offline", NSEDIR, "--index", "nifty200", "--out", uni])
        self.assertIn("no ind_nifty200list.csv", err)
        code, text, _ = run(["universe", "--offline", NSEDIR, "--include-be", "--out", uni])
        self.assertIn("Kept 19 NSE equities (series EQ and BE)", text)
        run(["universe", "--offline", NSEDIR, "--out", uni])      # back to the plain list for the next step

        # daily over that universe with the fixture charts: 14 of the 16 are in the file
        code, text, _ = run(["daily", "--universe", uni, "--offline", DAILY, "--now", "2026-10-21 09:00",
                             "--out", self.wl, "--min-volume", "0", "--min-price", "0"])
        self.assertEqual(code, 0)
        self.assertIn("Fetched 14 of 16 charts (2 failed or had no data)", text)
        doc = self.read(self.wl)
        self.assertEqual((doc["mode"], doc["universe"], doc["scanned"], doc["failed"], doc["exchange"]),
                         ("daily", 16, 14, 2, "NSE"))
        self.assertEqual([h["symbol"] for h in doc["hits"]], ["SBIN", "YESBANK"])
        self.assertEqual(doc["as_of"], "2026-10-19 close")
        self.assertEqual(doc["created_by"], "trader-in-scanner")
        self.assertIn("Rs 973.70", text)

        # the 10:15 scan
        code, text, _ = run(["orb", "--offline", WALL, "--now", "2026-10-21 10:15", "--min-price", "0",
                             "--out", self.wl])
        self.assertEqual(code, 0)
        self.assertIn("11 of 54 charts closed above their opening-range high by 10:15:", text)
        self.assertRegex(text, r"09:35  HDFCBANK\s+Rs 715\.10  range 709\.75 to 713\.05  \+0\.29% over")
        self.assertIn("not a list of stocks to buy", text)
        self.assertIn("(09:15 to 09:30)", text)
        self.assertIn("/trader-in-news SYMBOL", text)
        doc = self.read(self.wl)
        self.assertEqual({k: doc[k] for k in ("created_by", "created_at", "mode", "as_of", "universe", "scanned",
                                              "source")},
                         {"created_by": "trader-in-scanner", "created_at": "2026-10-21T04:45:00Z", "mode": "orb",
                          "as_of": "2026-10-21 10:15 IST", "universe": 55, "scanned": 54, "source": "yahoo"})
        self.assertEqual(len(doc["hits"]), 11)
        self.assertIn({"symbol": "HDFCBANK", "setups": ["orb"], "price": 715.1, "at": "09:35", "bar_start": "09:30",
                       "bar_index": 3, "or_high": 713.05, "or_low": 709.75, "pct_over": 0.29}, doc["hits"])

        # the hits read back as a watchlist, with --at instead of --now
        code, text, _ = run(["orb", "--offline", WALL, "--at", "10:15", "--watchlist", self.wl, "--min-price", "0",
                             "--json", "--no-write"])
        self.assertEqual(code, 0)
        out = json.loads(text)
        self.assertEqual((out["universe"], out["scanned"], len(out["hits"])), (11, 11, 11))

    def test_partial_stage_two_is_said(self):
        """The networked path with a fake Yahoo that answers from the Oct 21 bundle."""
        bundle = json.loads(scan._read_maybe_gz(WALL))
        calls = []

        def get(path):
            calls.append(path)
            if path.startswith("/v7/finance/spark"):
                res = []
                for y in path.split("symbols=")[1].split("&")[0].split(","):
                    sym = scan.bare(y.replace("%26", "&"))
                    r = ((bundle.get(sym + ".NS") or {}).get("chart") or {}).get("result")
                    if r:
                        closes = r[0]["indicators"]["quote"][0].get("close", [])
                        res.append({"symbol": sym + ".NS",
                                    "response": [dict(r[0], indicators={"quote": [{"close": closes}]})]})
                return json.dumps({"spark": {"result": res, "error": None}})
            sym = path.split("/chart/")[1].split("?")[0].replace("%26", "&")
            return json.dumps(bundle[sym])
        old_get, old_sleep, real_now = scan.yahoo_get, scan.SLEEP, scan.parse_now
        scan.yahoo_get, scan.SLEEP = get, (lambda s: None)
        scan.parse_now = lambda text: real_now(text or "2026-10-21 10:20")  # the machine clock, pinned
        uni = os.path.join(self.d, "u.txt")
        with open(uni, "w") as fh:
            fh.write("\n".join(sorted(k[:-3] for k in bundle)) + "\n")
        try:
            code, text, _ = run(["orb", "--universe", uni, "--now", "2026-10-21 10:15", "--min-price", "0",
                                 "--max-confirm", "10", "--no-write"])
        finally:
            scan.yahoo_get, scan.SLEEP, scan.parse_now = old_get, old_sleep, real_now
        self.assertEqual(code, 0)
        self.assertIn("54 usable; 34 candidates, 10 confirmed", text)
        self.assertIn("PARTIAL: 24 more candidates were not checked", text)
        self.assertIn("4 of the 10 checked charts closed above their opening-range high by 10:15", text)
        self.assertEqual(sum(1 for c in calls if c.startswith("/v8/")), 10)
        self.assertEqual(sum(1 for c in calls if c.startswith("/v7/")), 3)    # 55 symbols, 20 a request
        self.assertTrue(all("range=1d&interval=5m" in c for c in calls))
        self.assertTrue(all(".NS" in c for c in calls))

    def test_ampersand_and_hyphen_symbols_are_escaped_on_the_wire(self):
        paths = []
        old_get, old_sleep = scan.yahoo_get, scan.SLEEP
        scan.yahoo_get = lambda p: (paths.append(p), json.dumps({"spark": {"result": [], "error": None}}))[1]
        scan.SLEEP = lambda s: None
        try:
            run(["daily", "--symbols", "M&M,BAJAJ-AUTO", "--no-write", "--now", "2026-10-21 09:00"])
            run(["daily", "--symbols", "M&M", "--exchange", "BSE", "--no-write", "--now", "2026-10-21 09:00"])
        finally:
            scan.yahoo_get, scan.SLEEP = old_get, old_sleep
            scan.SUFFIX = ".NS"
        self.assertEqual(paths[0], "/v7/finance/spark?symbols=M%26M.NS,BAJAJ-AUTO.NS&range=3mo&interval=1d")
        self.assertEqual(paths[1], "/v7/finance/spark?symbols=M%26M.BO&range=3mo&interval=1d")

    def test_plain_messages_and_exit_codes(self):
        code, _, err = run(["orb", "--offline", WALL, "--now", "2026-10-17 10:15", "--out", self.wl])
        self.assertEqual(code, 1)
        self.assertIn("No session on Sat 2026-10-17 (weekend)", err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(os.path.exists(self.wl))
        code, _, err = run(["orb", "--offline", WALL, "--now", "2026-10-20 10:15", "--out", self.wl])
        self.assertIn("NSE holiday: Dussehra", err)
        code, _, err = run(["orb", "--offline", WALL, "--now", "2026-10-21 09:24", "--out", self.wl])
        self.assertIn("after 09:35", err)
        cfg = os.path.join(self.t, "config.json")
        os.makedirs(self.t)
        with open(cfg, "w") as fh:
            json.dump({"no_entries_after": "10:00"}, fh)
        code, _, err = run(["orb", "--offline", WALL, "--now", "2026-10-21 10:15", "--config", cfg])
        self.assertEqual(code, 1)
        self.assertIn("expired", err)
        # the default last entry time is 14:45 IST
        code, _, err = run(["orb", "--offline", WALL, "--now", "2026-10-21 14:50", "--config",
                            os.path.join(self.d, "nocfg.json")])
        self.assertIn("after 14:45", err)
        code, _, err = run(["orb", "--offline", WALL])
        self.assertIn("--at HH:MM", err)
        code, text, _ = run(["orb", "--offline", WALL, "--now", "2026-10-21 09:45", "--symbols", "TECHM",
                             "--out", self.wl])
        self.assertEqual(code, 1)                          # no breakout yet, but the empty list is written
        self.assertIn("No chart closed above its opening-range high by 09:45", text)
        self.assertEqual(self.read(self.wl)["hits"], [])
        code, _, err = run(["daily", "--universe", os.path.join(self.d, "nope.txt")])
        self.assertEqual(code, 1)
        self.assertIn("scan.py universe", err)
        code, _, err = run(["daily", "--offline", os.path.join(self.d, "nothing-here")])
        self.assertIn("no offline file", err)
        empty = os.path.join(self.d, "empty.json")
        with open(empty, "w") as fh:
            fh.write("{}")
        code, _, err = run(["daily", "--offline", empty])
        self.assertEqual(code, 1)
        self.assertIn("no symbols to scan", err)

    def test_offline_folder_of_v8_files(self):
        folder = os.path.join(self.d, "charts")
        os.makedirs(folder)
        bundle = json.loads(scan._read_maybe_gz(WALL))
        for sym in ("HDFCBANK", "ICICIBANK", "ITC", "ZOMATO"):
            with open(os.path.join(folder, sym + ".json"), "w") as fh:
                json.dump(bundle[sym + ".NS"], fh)
        # a file named like the Yahoo symbol works too, and so does a file with no name hint at all
        with open(os.path.join(folder, "TCS.NS.json"), "w") as fh:
            json.dump(bundle["TCS.NS"], fh)
        code, text, _ = run(["orb", "--offline", folder, "--now", "2026-10-21 10:15", "--no-write", "--json"])
        out = json.loads(text)
        self.assertEqual((out["universe"], out["scanned"], out["failed"]), (5, 4, 1))
        self.assertEqual([h["symbol"] for h in out["hits"]], ["HDFCBANK", "ICICIBANK"])
        self.assertEqual(code, 0)

    def test_symbol_lists(self):
        txt = os.path.join(self.d, "list.txt")
        with open(txt, "w") as fh:
            fh.write("# my list\nTCS|Tata Consultancy Services Limited\nitc\n\nTCS\nM&M.NS\n")
        self.assertEqual(scan.symbols_from_file(txt), ["TCS", "ITC", "TCS", "M&M"])
        js = os.path.join(self.d, "wl.json")
        with open(js, "w") as fh:
            json.dump({"hits": [{"symbol": "tcs"}, {"symbol": "ITC"}]}, fh)
        self.assertEqual(scan.symbols_from_file(js), ["TCS", "ITC"])
        code, text, _ = run(["daily", "--offline", DAILY, "--watchlist", txt, "--now", "2026-10-21 09:00",
                             "--json", "--no-write", "--min-volume", "0"])
        out = json.loads(text)
        self.assertEqual((out["universe"], out["scanned"]), (3, 3))        # TCS, ITC, M&M
        code, text, _ = run(["daily", "--offline", DAILY, "--limit", "3", "--now", "2026-10-21 09:00", "--json",
                             "--no-write", "--min-volume", "0"])
        self.assertEqual(json.loads(text)["universe"], 3)

    def test_daily_json(self):
        code, text, _ = run(["daily", "--offline", DAILY, "--now", "2026-10-21 16:00", "--json", "--no-write",
                             "--min-volume", "0", "--min-price", "0"])
        self.assertEqual(code, 0)
        out = json.loads(text)
        self.assertEqual(len(out["hits"]), 4)
        self.assertEqual(out["filters"], {"min_price": 0.0, "min_volume": 0, "min_value_cr": 0.0})
        self.assertEqual(out["note"], "A scan is a list of charts that match a rule, not a list of stocks to buy.")

    def test_default_floors_are_rupee_floors(self):
        code, text, _ = run(["daily", "--offline", DAILY, "--now", "2026-10-21 09:00", "--no-write"])
        self.assertIn("Rs 50+ and 2,00,000+ shares", text)


if __name__ == "__main__":
    unittest.main()
