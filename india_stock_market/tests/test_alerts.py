"""trader-in-alerts tests. Fixtures in tests/fixtures/trader-in-alerts/:

yahoo-HDFCBANK.json, -TCS, -SBIN, -INFY, -RELIANCE   REAL Yahoo v8 chart answers (range=1d, interval=1d) for
                  <SYMBOL>.NS, fetched 2026-10-21 after the close (regularMarketTime 15:29:20 IST).
yahoo-ZZZZ.json, yahoo-TATAMOTORS.json   REAL Yahoo HTTP 404 bodies ("No data found, symbol may be delisted"):
                  ZZZZ.NS does not exist; TATAMOTORS.NS answered the same on 2026-10-21.
plan-hdfcbank.json   trader-in-exit's own output for HDFCBANK on 2026-10-21 (entry 9:35 AM, bar 3), made
                  by running entry.py and exit.py on the real HDFCBANK 5-minute bars in tests/fixtures/trader-in-entry/.

Nothing is synthetic except where a test overwrites a price on purpose (the real 15:29 close is below the plan's stop,
so tests that need a price between the stop and the target set one, and say so)."""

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

from _load import load, ROOT, FIX

alerts = load("trader-in-alerts", "alerts")

QDIR = os.path.join(FIX, "trader-in-alerts")
PLAN = os.path.join(QDIR, "plan-hdfcbank.json")
DT = datetime.datetime
UA = "Mozilla/5.0 (compatible; trader-in-skill/1.0; +local)"

NSE_2026 = ["2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03", "2026-04-14", "2026-05-01",
            "2026-05-28", "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24",
            "2026-12-25"]
NSE_2027 = ["2027-01-26", "2027-04-14"]


def ist(text):
    return alerts.parse_now(text)


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = alerts.main(argv)
    return code, out.getvalue(), err.getvalue()


def plan_rules():
    with open(PLAN) as fh:
        return alerts.rules_from_plan(json.load(fh))


def with_price(folder, sym, price):
    """Copy the quote fixtures to `folder` with one SYNTHETIC price (the real one is below the plan's stop)."""
    for name in os.listdir(QDIR):
        if name.startswith("yahoo-"):
            shutil.copy(os.path.join(QDIR, name), folder)
    path = os.path.join(folder, "yahoo-%s.json" % sym)
    with open(path) as fh:
        d = json.load(fh)
    d["chart"]["result"][0]["meta"]["regularMarketPrice"] = price
    with open(path, "w") as fh:
        json.dump(d, fh)


class Calendar(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.d)             # so a stray trader-in/holidays.json never leaks in

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)

    def test_holidays_match_the_list_in_the_spec(self):
        self.assertEqual(sorted(alerts.NSE_HOLIDAYS), NSE_2026 + NSE_2027)
        for d in alerts.NSE_HOLIDAYS:
            self.assertLess(datetime.date.fromisoformat(d).weekday(), 5, d)
        self.assertFalse(hasattr(alerts, "NYSE_EARLY_CLOSE"))

    def test_ist_is_a_fixed_offset(self):
        self.assertEqual(alerts.to_ist(DT(2026, 7, 6, 3, 45)), DT(2026, 7, 6, 9, 15))
        self.assertEqual(alerts.to_ist(DT(2026, 12, 1, 3, 45)), DT(2026, 12, 1, 9, 15))
        self.assertEqual(alerts.ist_to_utc(DT(2026, 10, 21, 15, 10)), DT(2026, 10, 21, 9, 40))

    def test_parse_now(self):
        self.assertEqual(ist("2026-10-21T09:15"), DT(2026, 10, 21, 3, 45))
        self.assertEqual(ist("2026-10-19 10:15"), DT(2026, 10, 19, 4, 45))
        self.assertEqual(ist("2026-10-19 10:15 IST"), DT(2026, 10, 19, 4, 45))
        self.assertEqual(ist("2026-12-01T09:30"), DT(2026, 12, 1, 4, 0))
        self.assertEqual(ist("2026-10-13T20:00:01Z"), DT(2026, 10, 13, 20, 0, 1))
        with self.assertRaises(alerts.AlertError):
            ist("tomorrow")

    def test_market_status(self):
        st = alerts.market_status(ist("2026-10-21T10:00"))
        self.assertTrue(st["open"])
        self.assertEqual((st["opens"], st["closes"]), ("09:15", "15:30"))
        self.assertTrue(alerts.market_status(ist("2026-10-21T09:15"))["open"])
        before = alerts.market_status(ist("2026-10-21T09:14"))
        self.assertFalse(before["open"])
        self.assertEqual(before["next_open"], "2026-10-21 09:15")
        self.assertTrue(alerts.market_status(ist("2026-10-21T15:29"))["open"])
        after = alerts.market_status(ist("2026-10-21T15:30"))
        self.assertFalse(after["open"])
        self.assertEqual(after["next_open"], "2026-10-22 09:15")
        dussehra = alerts.market_status(ist("2026-10-20T11:00"))
        self.assertFalse(dussehra["open"])
        self.assertIn("Dussehra", dussehra["reason"])
        self.assertEqual(dussehra["next_open"], "2026-10-21 09:15")
        diwali = alerts.market_status(ist("2026-11-08T18:00"))         # Laxmi Pujan: a Sunday, muhurat only
        self.assertFalse(diwali["open"])
        self.assertEqual((diwali["reason"], diwali["next_open"]), ("weekend", "2026-11-09 09:15"))
        self.assertEqual(alerts.market_status(ist("2026-11-10T10:00"))["next_open"], "2026-11-11 09:15")
        self.assertEqual(alerts.market_status(ist("2026-10-17T10:00"))["reason"], "weekend")
        self.assertEqual(alerts.market_status(ist("2027-01-26T10:00"))["next_open"], "2027-01-27 09:15")
        self.assertTrue(alerts.market_status(ist("2026-10-21T10:00"))["calendar_known"])
        self.assertFalse(alerts.market_status(ist("2027-03-01T10:00"))["calendar_known"])    # only part of 2027 is listed

    def test_the_override_file(self):
        os.mkdir("trader-in")
        with open(os.path.join("trader-in", "holidays.json"), "w") as fh:
            json.dump({"2027-03-01": "Holi (from the NSE circular)"}, fh)
        st = alerts.market_status(ist("2027-03-01T10:00"))
        self.assertFalse(st["open"])
        self.assertIn("Holi", st["reason"])
        self.assertTrue(st["calendar_known"])
        self.assertEqual(st["next_open"], "2027-03-02 09:15")
        with open(os.path.join("trader-in", "holidays.json"), "w") as fh:
            fh.write("{not json")
        self.assertTrue(alerts.market_status(ist("2027-03-02T10:00"))["open"])      # a bad file is ignored


class Quotes(unittest.TestCase):
    def test_yahoo_fixtures(self):
        with open(os.path.join(QDIR, "yahoo-HDFCBANK.json")) as fh:
            q = alerts.parse_yahoo(fh.read(), "HDFCBANK")
        self.assertEqual(q["price"], 706.95)
        self.assertEqual(q["prev_close"], 712.0)
        self.assertEqual(q["time"], "2026-10-21T09:59:20Z")
        self.assertEqual(q["currency"], "INR")
        with open(os.path.join(QDIR, "yahoo-RELIANCE.json")) as fh:
            q = alerts.parse_yahoo(fh.read(), "RELIANCE")
        self.assertEqual((q["price"], q["prev_close"], q["open"]), (1209.0, 1202.0, q["open"]))
        self.assertIsNotNone(q["open"])

    def test_stooq_is_gone(self):
        for name in ("stooq_url", "parse_stooq"):
            self.assertFalse(hasattr(alerts, name), name)
        with self.assertRaises(alerts.AlertError) as cm:
            alerts.get_quotes(["TCS"], "stooq", QDIR)
        self.assertIn("only Yahoo", str(cm.exception))
        with self.assertRaises(SystemExit):                    # argparse refuses the choice
            run(["quote", "TCS", "--source", "stooq"])

    def test_urls_and_user_agent(self):
        self.assertEqual(alerts.UA, UA)
        self.assertEqual(alerts.yahoo_url("reliance"),
                         "https://query2.finance.yahoo.com/v8/finance/chart/RELIANCE.NS?range=1d&interval=1d")
        self.assertIn("//query1.finance.yahoo.com/", alerts.yahoo_url("TCS", alerts.YAHOO_HOSTS[1]))
        self.assertIn("/chart/M%26M.NS?", alerts.yahoo_url("M&M"))
        self.assertIn("/chart/BAJAJ-AUTO.NS?", alerts.yahoo_url("BAJAJ-AUTO"))
        self.assertIn("/chart/TCS.BO?", alerts.yahoo_url("TCS", exchange="BSE"))
        self.assertIn("/chart/TCS.BO?", alerts.yahoo_url("TCS.BO"))
        self.assertIn("/chart/^NSEI?", alerts.yahoo_url("^NSEI"))

    def test_offline_quotes_and_errors(self):
        q, errors = alerts.get_quotes(["HDFCBANK", "TCS", "ZZZZ", "NOPE"], "yahoo", QDIR)
        self.assertEqual(sorted(q), ["HDFCBANK", "TCS"])
        self.assertEqual(q["TCS"]["price"], 2529.0)
        self.assertEqual(len(errors), 2)
        self.assertIn("No data found", errors[0])
        self.assertIn("no offline quote file", errors[1])
        q, errors = alerts.get_quotes(["TATAMOTORS"], "yahoo", QDIR)
        self.assertEqual((q, len(errors)), ({}, 1))

    def test_offline_gz(self):
        d = tempfile.mkdtemp()
        try:
            with open(os.path.join(QDIR, "yahoo-SBIN.json"), "rb") as src:
                with gzip.open(os.path.join(d, "yahoo-SBIN.json.gz"), "wb") as dst:
                    dst.write(src.read())
            q, errors = alerts.get_quotes(["SBIN"], "yahoo", d)
            self.assertEqual((q["SBIN"]["price"], errors), (963.0, []))
        finally:
            shutil.rmtree(d)


class FakeNet(object):
    """Stands in for urllib: answers each request with the next status code."""

    def __init__(self, codes, body=None):
        self.codes, self.calls, self.sleeps = list(codes), [], []
        with open(os.path.join(QDIR, "yahoo-HDFCBANK.json")) as fh:
            self.body = body or fh.read()

    def urlopen(self, req, timeout=None):
        self.calls.append((req.full_url.split("/")[2], req.get_header("User-agent"), req.full_url))
        code = self.codes.pop(0)
        if code != 200:
            fp = io.BytesIO(b'{"chart":{"result":null,"error":{"code":"Not Found",'
                            b'"description":"No data found, symbol may be delisted"}}}' if code == 404 else b"")
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, fp)
        return io.BytesIO(self.body.encode("utf-8"))


class Network(unittest.TestCase):
    def setUp(self):
        self.saved = (alerts._urlopen, alerts._sleep)

    def tearDown(self):
        alerts._urlopen, alerts._sleep = self.saved

    def net(self, codes):
        f = FakeNet(codes)
        alerts._urlopen = f.urlopen
        alerts._sleep = f.sleeps.append
        return f

    def hosts(self, f):
        return [h.split(".")[0] for h, _, _ in f.calls]

    def test_query2_first_with_the_user_agent(self):
        f = self.net([200])
        q, errors = alerts.get_quotes(["HDFCBANK"])
        self.assertEqual((q["HDFCBANK"]["price"], errors), (706.95, []))
        self.assertEqual(f.calls, [("query2.finance.yahoo.com", UA,
                                    "https://query2.finance.yahoo.com/v8/finance/chart/HDFCBANK.NS?range=1d&interval=1d")])

    def test_bse_and_escaped_symbols(self):
        f = self.net([200, 200])
        alerts.get_quotes(["HDFCBANK", "M&M"], exchange="BSE")
        self.assertIn("/chart/HDFCBANK.BO?", f.calls[0][2])
        self.assertIn("/chart/M%26M.BO?", f.calls[1][2])

    def test_one_retry_with_a_pause_on_429(self):
        f = self.net([429, 200])
        self.assertEqual(alerts.get_quotes(["HDFCBANK"])[0]["HDFCBANK"]["price"], 706.95)
        self.assertEqual(self.hosts(f), ["query2", "query2"])
        self.assertEqual(f.sleeps, [alerts.BACKOFF])

    def test_falls_back_to_the_second_yahoo_host_on_429_and_5xx(self):
        f = self.net([429, 429, 200])
        self.assertIn("HDFCBANK", alerts.get_quotes(["HDFCBANK"])[0])
        self.assertEqual(self.hosts(f), ["query2", "query2", "query1"])
        f = self.net([503, 200])
        self.assertIn("HDFCBANK", alerts.get_quotes(["HDFCBANK"])[0])
        self.assertEqual(self.hosts(f), ["query2", "query1"])
        f = self.net([500, 502])
        q, errors = alerts.get_quotes(["HDFCBANK"])
        self.assertEqual(q, {})
        self.assertIn("query1.finance.yahoo.com/v8/finance/chart/HDFCBANK.NS answered HTTP 502", errors[0])

    def test_a_404_is_yahoos_answer_and_a_403_is_not_retried(self):
        f = self.net([404])
        q, errors = alerts.get_quotes(["NOPE"])
        self.assertIn("No data found", errors[0])
        self.assertEqual(self.hosts(f), ["query2"])
        f = self.net([403])
        q, errors = alerts.get_quotes(["HDFCBANK"])
        self.assertIn("HTTP 403", errors[0])
        self.assertEqual(self.hosts(f), ["query2"])

    def test_a_pause_between_symbols(self):
        f = self.net([200, 200])
        alerts.get_quotes(["HDFCBANK", "TCS"])
        self.assertEqual(f.sleeps, [alerts.PAUSE])


class Rules(unittest.TestCase):
    def setUp(self):
        self.q, _ = alerts.get_quotes(["HDFCBANK", "INFY", "SBIN", "TCS"], "yahoo", QDIR)
        self.open = alerts.market_status(ist("2026-10-21T10:00"))
        self.now = ist("2026-10-21T10:00")

    def at(self, text, rules, state=None, quotes=None):
        now = ist(text)
        return alerts.evaluate(rules, self.q if quotes is None else quotes, alerts.market_status(now),
                               state or {}, now)

    def test_a_target_rings_once(self):
        rules = [{"id": "tcs-2500", "symbol": "TCS", "type": "above", "price": 2500}]
        rings, st = alerts.evaluate(rules, self.q, self.open, {}, self.now)
        self.assertEqual(len(rings), 1)
        self.assertIn("TCS is Rs 2,529.00: at or above your alert level Rs 2,500.00", rings[0]["message"])
        rings, st = alerts.evaluate(rules, self.q, self.open, st, self.now)
        self.assertEqual(rings, [])

    def test_stop_and_rearm(self):
        rules = [{"id": "sbin-stop", "symbol": "SBIN", "type": "stop", "price": 970, "rearm": True}]
        rings, st = alerts.evaluate(rules, self.q, self.open, {}, self.now)
        self.assertIn("your stop Rs 970.00", rings[0]["message"])
        self.q["SBIN"]["price"] = 975.0
        rings, st = alerts.evaluate(rules, self.q, self.open, st, self.now)
        self.assertEqual(rings, [])
        self.assertNotIn("sbin-stop", st["rung"])
        self.q["SBIN"]["price"] = 960.5
        rings, st = alerts.evaluate(rules, self.q, self.open, st, self.now)
        self.assertEqual(len(rings), 1)

    def test_pct_move_from_previous_close(self):
        big = [{"id": "sbin-3", "symbol": "SBIN", "type": "pct_move", "pct": 3}]
        self.assertEqual(alerts.evaluate(big, self.q, self.open, {}, self.now)[0], [])
        small = [{"id": "sbin-1", "symbol": "SBIN", "type": "pct_move", "pct": 1, "direction": "down"}]
        rings, st = alerts.evaluate(small, self.q, self.open, {}, self.now)
        self.assertIn("-1.10%", rings[0]["message"])
        self.assertEqual(alerts.evaluate(small, self.q, self.open, st, self.now)[0], [])
        up = [{"id": "sbin-up", "symbol": "SBIN", "type": "pct_move", "pct": 1, "direction": "up"}]
        self.assertEqual(alerts.evaluate(up, self.q, self.open, {}, self.now)[0], [])
        infy = [{"id": "infy-3", "symbol": "INFY", "type": "pct_move", "pct": 3}]
        rings, _ = self.at("2026-10-21 10:52", infy)
        self.assertIn("INFY moved +3.30% to Rs 1,168.00 (from Rs 1,130.70)", rings[0]["message"])

    def test_opening_bell_once_per_trading_day(self):
        rules = [{"id": "bell", "type": "opening_bell"}]
        closed = alerts.market_status(ist("2026-10-21T09:14"))
        self.assertEqual(alerts.evaluate(rules, {}, closed, {}, ist("2026-10-21T09:14"))[0], [])
        opened = alerts.market_status(ist("2026-10-21T09:15"))
        rings, st = alerts.evaluate(rules, {}, opened, {}, ist("2026-10-21T09:15"))
        self.assertIn("Opening bell: the NSE is open (2026-10-21 09:15 IST", rings[0]["message"])
        self.assertEqual(alerts.evaluate(rules, {}, self.open, st, ist("2026-10-21T11:00"))[0], [])
        holiday = alerts.market_status(ist("2026-10-20T09:30"))             # Dussehra: the bell does not ring
        self.assertEqual(alerts.evaluate(rules, {}, holiday, {}, ist("2026-10-20T09:30"))[0], [])
        nxt = alerts.market_status(ist("2026-10-22T09:16"))
        self.assertEqual(len(alerts.evaluate(rules, {}, nxt, st, ist("2026-10-22T09:16"))[0]), 1)

    def test_the_plan_gives_a_stop_a_target_and_a_flat_by_alert(self):
        rules = plan_rules()
        self.assertEqual([(r["id"], r["type"]) for r in rules],
                         [("hdfcbank-plan-stop", "stop"), ("hdfcbank-plan-target", "target"), ("hdfcbank-flat-by", "time")])
        self.assertEqual((rules[0]["price"], rules[1]["price"]), (711.4, 718.8))
        self.assertEqual((rules[2]["at"], rules[2]["label"]), ("15:10", "flat by 15:10"))
        self.assertNotIn("before_close", rules[2])
        self.assertTrue(all(r["date"] == "2026-10-21" for r in rules))
        q = json.loads(json.dumps(self.q))
        q["HDFCBANK"]["price"] = 716.0                       # SYNTHETIC: between the stop and the target
        rings, st = self.at("2026-10-21 10:52", rules, quotes=q)
        self.assertEqual(rings, [])
        q["HDFCBANK"]["price"] = 711.10
        rings, st = self.at("2026-10-21 11:30", rules, st, q)
        self.assertEqual([r["id"] for r in rings], ["hdfcbank-plan-stop"])
        self.assertIn("HDFCBANK is Rs 711.10: at or below your stop Rs 711.40 (plan stop: opening-range midpoint)",
                      rings[0]["message"])
        q["HDFCBANK"]["price"] = 718.80
        self.assertEqual([r["id"] for r in self.at("2026-10-21 12:00", rules, st, q)[0]], ["hdfcbank-plan-target"])

    def test_the_real_close_was_below_the_stop(self):
        rings, st = self.at("2026-10-21 15:35", plan_rules())     # the real 706.95 quote, after the close
        self.assertEqual([r["id"] for r in rings], ["hdfcbank-plan-stop", "hdfcbank-flat-by"])
        self.assertIn("HDFCBANK last Rs 706.95: at or below your stop Rs 711.40", rings[0]["message"])

    def test_flat_by_rings_once_per_trading_day_at_1510(self):
        rules = plan_rules()[2:]
        self.assertEqual(self.at("2026-10-21 15:09", rules)[0], [])
        rings, st = self.at("2026-10-21 15:10", rules)
        self.assertEqual(len(rings), 1)
        msg = rings[0]["message"]
        self.assertIn("Flat by 15:10: it is 15:10 IST (set for 15:10), the market closes at 15:30", msg)
        self.assertIn("ticket.py flatten --symbol HDFCBANK", msg)
        self.assertIn("15:15-15:20", msg)
        self.assertEqual(self.at("2026-10-21 15:12", rules, st)[0], [])
        rings, _ = self.at("2026-10-21 15:40", rules)
        self.assertIn("the market has closed", rings[0]["message"])
        self.assertEqual(self.at("2026-10-22 15:11", rules, st)[0], [])     # plan rules: their day only

    def test_a_time_alert_needs_a_trading_day(self):
        rule = [{"id": "flat", "type": "time", "at": "15:10", "label": "flat by 15:10"}]
        self.assertEqual(self.at("2026-10-17 15:11", rule)[0], [])         # Saturday: no session
        self.assertEqual(self.at("2026-10-20 15:11", rule)[0], [])         # Dussehra
        rings, st = self.at("2026-12-01 15:10", rule)
        self.assertEqual(len(rings), 1)
        self.assertEqual(st["rung"]["flat"], "2026-12-01T09:40:00Z")      # 15:10 IST is 09:40 UTC, in any month
        rings, st = self.at("2026-07-06 15:10", rule)
        self.assertEqual(st["rung"]["flat"], "2026-07-06T09:40:00Z")

    def test_the_example_rules_are_valid(self):
        with open(os.path.join(ROOT, "trader-in-alerts", "alerts.example.json")) as fh:
            rules = json.load(fh)["rules"]
        for r in rules:
            alerts.validate(r)
        self.assertEqual([r for r in rules if r["id"].startswith("hdfcbank-")], plan_rules())

    def test_bad_rules(self):
        with self.assertRaises(alerts.AlertError):
            alerts.evaluate([{"id": "x", "type": "moon"}], {}, self.open, {}, self.now)
        with self.assertRaises(alerts.AlertError):
            alerts.evaluate([{"id": "x", "type": "above", "symbol": "TCS"}], {}, self.open, {}, self.now)
        with self.assertRaises(alerts.AlertError):
            alerts.evaluate([{"id": "x", "type": "time", "at": "4pm"}], {}, self.open, {}, self.now)
        with self.assertRaises(alerts.AlertError):
            alerts.rules_from_plan({"symbol": "HDFCBANK", "stop": 711.4})

    def test_a_bse_plan_watches_the_bo_symbol(self):
        with open(PLAN) as fh:
            plan = dict(json.load(fh), exchange="BSE")
        rules = alerts.rules_from_plan(plan)
        self.assertEqual({r["symbol"] for r in rules}, {"HDFCBANK.BO"})
        self.assertEqual(rules[0]["id"], "hdfcbank-plan-stop")


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.rules = os.path.join(self.d, "alerts.json")
        self.state = os.path.join(self.d, "state", "alerts.json")
        self.prices = os.path.join(self.d, "prices.json")
        self.cwd = os.getcwd()
        os.chdir(self.d)
        self.q = os.path.join(self.d, "quotes")
        os.mkdir(self.q)
        with_price(self.q, "HDFCBANK", 716.0)         # SYNTHETIC price between the stop and the target

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)

    def check(self, now, folder=None):
        return run(["check", "--rules", self.rules, "--state", self.state, "--prices-out", self.prices,
                    "--offline", folder or self.q, "--now", now])

    def test_the_plan_day_from_the_plan(self):
        code, text, _ = run(["add", "--from-plan", "--plan", PLAN, "--rules", self.rules, "--state", self.state,
                             "--config", os.path.join(self.d, "none")])
        self.assertEqual(code, 0)
        self.assertIn("Added hdfcbank-flat-by", text)
        self.assertEqual(run(["add", "--rules", self.rules, "--opening-bell"])[0], 0)

        code, text, _ = self.check("2026-10-21 09:16")
        self.assertEqual(code, 0)                                      # the opening bell rings first
        self.assertIn("ALERT Opening bell", text)
        code, text, _ = self.check("2026-10-21 09:17")
        self.assertEqual(code, 1)
        self.assertIn("Nothing hit. 4 rule(s) watched today, HDFCBANK Rs 716.00.", text)
        with open(self.prices) as fh:
            doc = json.load(fh)
        self.assertEqual(doc["prices"], {"HDFCBANK": 716.0})
        self.assertEqual(doc["detail"]["HDFCBANK"]["time"], "2026-10-21T09:59:20Z")
        self.assertEqual(doc["detail"]["HDFCBANK"]["fetched"], "2026-10-21T03:47:00Z")

        code, text, _ = self.check("2026-10-21 15:10")
        self.assertEqual(code, 0)
        self.assertIn("ALERT Flat by 15:10", text)
        self.assertIn("not an order", text)
        self.assertIn("cancel the other leg", text)
        self.assertEqual(self.check("2026-10-21 15:12")[0], 1)
        code, text, _ = self.check("2026-10-22 10:00")
        self.assertIn("ALERT Opening bell", text)
        code, text, _ = self.check("2026-10-22 10:05")
        self.assertIn("Nothing hit. 1 rule(s) watched today.", text)
        code, text, _ = self.check("2026-10-20 10:05")                 # Dussehra: the market is closed
        self.assertIn("NSE closed (2026-10-20 10:05 IST, NSE holiday: Dussehra)", text)

        # a new plan replaces the plan rules and re-arms them
        code, text, _ = run(["add", "--from-plan", "--plan", PLAN, "--rules", self.rules, "--state", self.state])
        with open(self.rules) as fh:
            ids = [r["id"] for r in json.load(fh)["rules"]]
        self.assertEqual(sorted(ids), ["hdfcbank-flat-by", "hdfcbank-plan-stop", "hdfcbank-plan-target", "opening-bell"])
        with open(self.state) as fh:
            self.assertNotIn("hdfcbank-flat-by", json.load(fh)["rung"])

    def test_the_real_quote_rings_the_stop(self):
        run(["add", "--from-plan", "--plan", PLAN, "--rules", self.rules, "--state", self.state,
             "--config", os.path.join(self.d, "none")])
        code, text, _ = self.check("2026-10-21 10:00", QDIR)       # the real 15:29 close, 706.95, below 711.40
        self.assertEqual(code, 0)
        self.assertIn("ALERT HDFCBANK is Rs 706.95: at or below your stop Rs 711.40", text)

    def test_portfolio_evening_and_morning(self):
        for args in (["--opening-bell"], ["--symbol", "TCS", "--above", "2600"], ["--symbol", "SBIN", "--stop", "950"]):
            code, _, _ = run(["add", "--rules", self.rules] + args)
            self.assertEqual(code, 0)
        code, _, err = run(["add", "--rules", self.rules, "--symbol", "TCS", "--above", "2600"])
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)

        code, text, _ = self.check("2026-10-20T20:00")
        self.assertEqual(code, 1)
        self.assertIn("Nothing hit", text)
        with open(self.prices) as fh:
            doc = json.load(fh)
        self.assertEqual(doc["prices"], {"TCS": 2529.0, "SBIN": 963.0})

        code, text, _ = self.check("2026-10-21T09:16")
        self.assertEqual(code, 0)
        self.assertIn("ALERT Opening bell", text)
        code, text, _ = self.check("2026-10-21T09:45")
        self.assertEqual(code, 1)

        code, text, _ = run(["list", "--rules", self.rules, "--state", self.state])
        self.assertIn("rang", text)
        self.assertEqual(run(["reset", "opening-bell", "--state", self.state])[0], 0)
        self.assertEqual(run(["reset", "opening-bell", "--state", self.state])[0], 1)

    def test_add_time_and_target(self):
        code, text, _ = run(["add", "--rules", self.rules, "--at", "15:10", "--label", "flat by 15:10",
                             "--symbol", "hdfcbank"])
        self.assertEqual(code, 0)
        code, text, _ = run(["add", "--rules", self.rules, "--symbol", "HDFCBANK", "--target", "718.80",
                             "--date", "2026-10-21"])
        self.assertEqual(code, 0)
        code, text, _ = run(["add", "--rules", self.rules, "--symbol", "M&M.BO", "--stop", "3100"])
        self.assertEqual(code, 0)
        with open(self.rules) as fh:
            rules = json.load(fh)["rules"]
        self.assertEqual(rules[0], {"id": "time-1510", "type": "time", "at": "15:10", "label": "flat by 15:10",
                                    "symbol": "HDFCBANK"})
        self.assertEqual(rules[1], {"id": "hdfcbank-target-718.80", "symbol": "HDFCBANK", "type": "target",
                                    "price": 718.8, "date": "2026-10-21"})
        self.assertEqual((rules[2]["id"], rules[2]["symbol"]), ("m&m-stop-3100", "M&M.BO"))
        self.assertEqual(run(["add", "--rules", self.rules, "--at", "4pm"])[0], 1)
        code, _, err = run(["add", "--rules", self.rules, "--from-plan", "--plan", os.path.join(self.d, "none")])
        self.assertEqual(code, 1)
        self.assertIn("no plan", err)

    def test_quote_write_merges(self):
        code, text, _ = run(["quote", "TCS", "SBIN", "--offline", QDIR, "--write", self.prices,
                             "--now", "2026-10-21T09:59:21Z"])
        self.assertEqual(code, 0)
        self.assertIn("TCS          Rs 2,529.00", text)
        self.assertIn("delayed", text)
        run(["quote", "INFY", "--offline", QDIR, "--write", self.prices])
        with open(self.prices) as fh:
            doc = json.load(fh)
        self.assertEqual(sorted(doc["prices"]), ["INFY", "SBIN", "TCS"])
        self.assertEqual(doc["detail"]["SBIN"]["prev_close"], 973.7)
        self.assertEqual(doc["detail"]["SBIN"]["fetched"], "2026-10-21T09:59:21Z")

    def test_quote_holdings_from_portfolio_and_plan(self):
        pf = os.path.join(self.d, "portfolio.json")
        with open(pf, "w") as fh:
            json.dump({"cash": 0, "positions": [{"symbol": "SBIN", "shares": 1}]}, fh)
        code, text, _ = run(["quote", "--holdings", "--portfolio", pf, "--plan", PLAN, "--offline", QDIR, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(sorted(json.loads(text)["quotes"]), ["HDFCBANK", "SBIN"])

    def test_the_config_exchange_is_used_for_quotes(self):
        os.mkdir("trader-in")
        with open(os.path.join("trader-in", "config.json"), "w") as fh:
            json.dump({"exchange": "BSE"}, fh)
        f = FakeNet([200])
        saved = (alerts._urlopen, alerts._sleep)
        alerts._urlopen, alerts._sleep = f.urlopen, f.sleeps.append
        try:
            code, text, _ = run(["quote", "HDFCBANK"])
        finally:
            alerts._urlopen, alerts._sleep = saved
        self.assertEqual(code, 0)
        self.assertIn("/chart/HDFCBANK.BO?", f.calls[0][2])
        with open(os.path.join("trader-in", "config.json"), "w") as fh:
            json.dump({"exchange": "LSE"}, fh)
        code, _, err = run(["quote", "HDFCBANK", "--offline", QDIR])
        self.assertEqual(code, 1)
        self.assertIn("NSE or BSE", err)

    def test_clock_exit_codes(self):
        self.assertEqual(run(["clock", "--now", "2026-10-21 10:15"])[0], 0)
        code, text, _ = run(["clock", "--now", "2026-12-25T10:00"])
        self.assertEqual(code, 1)
        self.assertIn("Christmas", text)
        code, text, _ = run(["clock", "--now", "2026-10-20 10:00"])
        self.assertIn("Next open: 2026-10-21 09:15 IST", text)
        code, text, _ = run(["clock", "--now", "2027-03-01 10:00"])
        self.assertIn("complete for 2026 only", text)

    def test_check_without_rules(self):
        code, _, err = run(["check", "--rules", self.rules, "--offline", QDIR])
        self.assertEqual(code, 1)
        self.assertIn("no rules", err)


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(ROOT, "trader-in-alerts", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("---\nname: trader-in-alerts\n"))
        safety = text[text.index("## Safety"):]
        for must in ("not financial advice", "Paper trading by default", "Always allow", "never in the chat"):
            self.assertIn(must, safety)
        low = " ".join(text.lower().split())
        for must in ("09:15", "15:10", "ist", "yahoo", "stooq", "holidays.json", "nse circular", "rs 711.40",
                     "rs 718.80", "not an order", "/trader-in-exit", "cancel the other leg"):
            self.assertIn(must, low)
        for never in ("\u2014", "nyse", "new york", "pro" + "fit"):
            self.assertNotIn(never, low)


if __name__ == "__main__":
    unittest.main()
