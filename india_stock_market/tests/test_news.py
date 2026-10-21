"""Tests for trader-in-news (india/trader-in-news/news.py). Offline.

Fixtures under india/tests/fixtures/trader-in-news/ are REAL files fetched on 2026-10-21 unless noted:
  yahoo-TCS.xml, yahoo-INFY.xml, yahoo-M_M.xml   Yahoo Finance headline RSS for TCS.NS / INFY.NS / M&M.NS
  yahoo-RELIANCE.xml, yahoo-HDFCBANK.xml          the real, EMPTY feeds Yahoo returned for these two names
  nse-TCS.json, nse-INFY.json, nse-M_M.json, nse-RELIANCE.json
                                                  NSE's corporate-announcements API, 2026-10-01 to 10-21
  chart-TCS.json, chart-INFY.json                 Yahoo v8 chart, range=1d interval=5m, after the close
  bse-RELIANCE.json                               SYNTHETIC. BSE answered this tool with HTTP 403, so
                                                  no real BSE answer exists; the file only exercises the
                                                  parser and the fallback path. It says so in its own _comment.
"""

import datetime
import io
import json
import os
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

news = load("trader-in-news", "news")
DIR = os.path.join(FIX, "trader-in-news")
NOW = "2026-10-21T17:00:00+05:30"     # 11:30 UTC, after the Oct 21 close (15:30 IST)
UTC = datetime.timezone.utc


def raw(name):
    with open(os.path.join(DIR, name), "rb") as fh:
        return fh.read()


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = news.main(args)
    return code, out.getvalue(), err.getvalue()


class Feeds(unittest.TestCase):
    def test_yahoo_rss(self):
        items = news.parse_rss(raw("yahoo-TCS.xml"), "TCS")
        self.assertEqual(len(items), 14)
        first = items[0]
        self.assertEqual(first["title"], "Haiintel Appoints Former TCS Business Unit Head Karthik Sukumaran as CEO")
        self.assertEqual(first["time"], datetime.datetime(2026, 10, 15, 13, 33, tzinfo=UTC))
        self.assertTrue(first["link"].startswith("https://finance.yahoo.com/"))
        self.assertTrue(first["id"].startswith("rss:"))
        self.assertEqual(news.parse_rss(raw("yahoo-RELIANCE.xml"), "RELIANCE"), [])    # a real empty feed

    def test_nse_announcements(self):
        items = news.parse_nse_announcements(raw("nse-TCS.json"), "TCS")
        self.assertEqual(len(items), 19)
        board = [i for i in items if i["form"] == "Outcome of Board Meeting"][0]
        self.assertTrue(board["important"])
        self.assertEqual(board["title"], "Tata Consultancy Services Limited announcement: Outcome of Board Meeting")
        self.assertIn("financial results for the period ended September 30, 2026", board["summary"])
        self.assertEqual(board["source"], "NSE announcement")
        self.assertEqual(board["kind"], "filing")
        self.assertTrue(board["id"].startswith("nse:"))
        self.assertTrue(board["link"].startswith("https://nsearchives.nseindia.com/corporate/"))
        # NSE prints IST wall-clock: 08-Oct-2026 15:40:12 IST is 10:10:12 UTC
        self.assertEqual(board["time"], datetime.datetime(2026, 10, 8, 10, 10, 12, tzinfo=UTC))
        news.tag([board], {"TCS": None})
        self.assertEqual(board["tags"][0], "earnings")
        updates = [i for i in items if i["form"] == "Updates"][0]
        self.assertFalse(updates["important"])

    def test_nse_block_page_is_a_plain_error(self):
        with self.assertRaises(news.NewsError) as cm:
            news.parse_nse_announcements(b"<html>Access Denied</html>", "TCS")
        self.assertIn("block page", str(cm.exception))
        with self.assertRaises(news.NewsError):
            news.parse_nse_announcements(b'"just a string"', "TCS")
        self.assertEqual(news.parse_nse_announcements(b"[]", "TCS"), [])

    def test_bse_announcements_synthetic(self):
        items = news.parse_bse_announcements(raw("bse-RELIANCE.json"), "RELIANCE")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["source"], "BSE announcement")
        self.assertEqual(items[0]["time"], datetime.datetime(2026, 10, 20, 11, 15, 10, 123000, tzinfo=UTC))  # IST -> UTC
        self.assertEqual(items[0]["link"], "https://www.bseindia.com/xml-data/corpfiling/AttachLive/synthetic-0001.pdf")
        self.assertEqual(items[1]["link"], "")
        with self.assertRaises(news.NewsError):
            news.parse_bse_announcements(b"<HTML>Access Denied</HTML>", "RELIANCE")

    def test_times(self):
        self.assertEqual(news.parse_time("Tue, 13 Oct 2026 20:02:03 +0000").hour, 20)
        self.assertEqual(news.parse_time("2026-09-01T16:30:35-04:00").hour, 20)
        self.assertEqual(news.parse_time("2026-10-21T10:15:00+05:30").hour, 4)
        self.assertIsNone(news.parse_time("soon"))

    def test_yahoo_symbols(self):
        self.assertEqual(news.yahoo_symbol("M&M"), "M%26M.NS")
        self.assertEqual(news.yahoo_symbol("bajaj-auto"), "BAJAJ-AUTO.NS")
        self.assertEqual(news.yahoo_symbol("TCS", ".BO"), "TCS.BO")
        self.assertEqual(news.yahoo_symbol("RELIANCE.NS"), "RELIANCE.NS")
        self.assertEqual(news.yahoo_symbol("^NSEI"), "^NSEI")
        self.assertEqual((news.bare("reliance.ns"), news.bare("M&M"), news.bare("500325")),
                         ("RELIANCE", "M&M", "500325"))
        self.assertEqual(news.safe_name("M&M"), "M_M")


class Tagging(unittest.TestCase):
    def test_touches_and_tags(self):
        items = news.parse_rss(raw("yahoo-TCS.xml"), "TCS")
        watch = {"TCS": "Tata Consultancy Services", "INFY": "Infosys", "RELIANCE": None}
        news.tag(items, watch)
        by = {i["title"][:24]: i for i in items}
        infosys = by["Infosys sees no material"]
        self.assertEqual(infosys["touches"], ["INFY", "TCS"])       # the feed is TCS's, the story names Infosys
        self.assertEqual(by["Haiintel Appoints Former"]["tags"], ["people"])

    def test_the_real_tcs_results_day_filings(self):
        items = news.tag(news.parse_nse_announcements(raw("nse-TCS.json"), "TCS"), {"TCS": None})
        div = [i for i in items if i["form"] == "Dividend"][0]
        self.assertIn("capital", div["tags"])            # "Interim Dividend of Rs. 12 per equity share"
        self.assertTrue(div["important"])
        pr = [i for i in items if i["form"] == "Press Release"][0]
        self.assertIn("earnings", pr["tags"])            # "... TCS Q2"
        acq = [i for i in items if "completion of acquisition" in i["summary"]][0]
        self.assertIn("deal", acq["tags"])
        self.assertFalse(acq["important"])               # filed under "General Updates": not flagged by category

    def test_indian_keywords(self):
        cases = {
            "Q2 results: net profit rises 8% year on year": "earnings",
            "Board declares interim dividend of Rs 12": "capital",
            "Company announces bonus issue 1:1": "capital",
            "Stock split approved, face value cut to Re 1": "capital",
            "Board approves share buyback at Rs 4,000": "capital",
            "Promoter sells 2% via block deal, shares slip": "flow",
            "SEBI issues show-cause notice to the company": "regulatory",
            "Company bags Rs 2,000 crore order from NHAI": "orders",
            "Wins order worth Rs 500 crore for metro project": "orders",
            "Promoter pledge rises to 40% of holding": "promoter",
            "Brokerage issues rating upgrade, raises target price": "analyst",
            "Stock hits upper circuit after results": "halt",
            "Nifty, Sensex fall as RBI policy nears; FIIs sell": "macro",
            "Order win lifts L&T": "orders",
        }
        for title, want in cases.items():
            it = {"id": "x", "source": "Yahoo Finance", "kind": "headline", "ticker": "TCS", "title": title,
                  "summary": "", "link": "", "time": None}
            tags = news.tag([it], {"TCS": None})[0]["tags"]
            self.assertIn(want, tags, title)
        # the US-style tags still work
        it = {"id": "x", "source": "Yahoo Finance", "kind": "headline", "ticker": "TCS",
              "title": "Trading halted in XYZ after FDA approval; futures rise before CPI", "summary": "",
              "link": "", "time": None}
        tags = news.tag([it], {"TCS": None})[0]["tags"]
        for t in ("halt", "regulatory", "macro"):
            self.assertIn(t, tags)

    def test_symbol_mentions(self):
        watch = {"RELIANCE": None, "ITC": None, "M&M": None, "LT": "Larsen & Toubro"}
        mk = lambda title: {"id": title, "source": "Yahoo Finance", "kind": "headline", "ticker": "TCS",
                            "title": title, "summary": "", "link": "", "time": None}
        items = news.tag([mk("RELIANCE jumps on retail demerger news"), mk("Cigarette makers face tax: ITC falls"),
                          mk("Mahindra rises (M&M) on tractor sales"), mk("NSE: ITC hits a 52-week high"),
                          mk("Larsen & Toubro wins order")], watch)
        self.assertEqual(items[0]["touches"], ["RELIANCE"])
        self.assertEqual(items[1]["touches"], [])        # a bare 3-letter symbol is not enough without a marker
        self.assertEqual(items[2]["touches"], ["M&M"])
        self.assertEqual(items[3]["touches"], ["ITC"])
        self.assertEqual(items[4]["touches"], ["LT"])    # by company name

    def test_dedupe_merges_the_same_story(self):
        a = news.parse_rss(raw("yahoo-INFY.xml"), "INFY")
        b = news.parse_rss(raw("yahoo-INFY.xml"), "TCS")
        items = news.dedupe(news.tag(a + b, {"INFY": None, "TCS": None}))
        self.assertEqual(len(items), 16)
        self.assertEqual(items[0]["touches"], ["INFY", "TCS"])


class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state", "news.json")
        none = os.path.join(self.tmp.name, "none.json")
        self.base = ["--offline", DIR, "--state", self.state, "--now", NOW, "--portfolio", none,
                     "--watchlist", none, "--plan", none, "--config", none]

    def tearDown(self):
        self.tmp.cleanup()

    def test_new_items_once_newest_first(self):
        code, out, err = run(["--tickers", "TCS", "INFY", "--hours", "72", "--json"] + self.base)
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        times = [i["time"] for i in data["items"]]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertTrue(all(i["time"] >= "2026-10-18T11:30" for i in data["items"]))
        kinds = {i["kind"] for i in data["items"]}
        self.assertEqual(kinds, {"headline", "filing"})
        self.assertEqual([m["ticker"] for m in data["moves"]], ["INFY", "TCS"])
        self.assertEqual(data["notes"], [])
        code, out, _ = run(["--tickers", "TCS", "INFY", "--hours", "72"] + self.base)
        self.assertEqual(code, 1)
        self.assertIn("Nothing new.", out)

    def test_filings_show_in_a_wider_window(self):
        code, out, err = run(["--tickers", "TCS", "--hours", "400"] + self.base)
        self.assertEqual(code, 0, err)
        self.assertIn("! 2026-10-08 15:40 IST  TCS", out)      # the results day, in IST
        self.assertIn("NSE announcement", out)
        self.assertIn("Outcome of Board Meeting", out)
        self.assertIn("financial results for the period ended September 30, 2026", out)
        self.assertIn("Not financial advice", out)
        self.assertIn("Checked 2026-10-21 17:00 IST", out)
        self.assertNotIn(chr(0x2014), out)
        self.assertNotIn("ET", [w for w in out.split() if w.isupper() and len(w) == 2])

    def test_no_filings_flag(self):
        code, out, _ = run(["--tickers", "TCS", "--hours", "400", "--no-filings", "--dry-run"] + self.base)
        self.assertNotIn("NSE announcement", out)
        code, out, _ = run(["--tickers", "TCS", "--hours", "400", "--no-sec", "--dry-run"] + self.base)
        self.assertNotIn("NSE announcement", out)             # --no-sec is kept as an alias

    def test_tickers_from_watchlist_and_plan(self):
        wl = os.path.join(self.tmp.name, "watchlist.json")
        with open(wl, "w") as fh:
            json.dump({"created_by": "trader-in-scanner", "hits": [{"symbol": "M&M", "setups": ["orb"]}]}, fh)
        plan = os.path.join(self.tmp.name, "plan.json")
        with open(plan, "w") as fh:
            json.dump({"created_by": "trader-in-exit", "symbol": "TCS"}, fh)
        self.assertEqual(sorted(news.watch_from_files("/nonexistent.json", wl, plan)), ["M&M", "TCS"])
        args = list(self.base)
        args[args.index("--watchlist") + 1] = wl
        args[args.index("--plan") + 1] = plan
        code, out, err = run(["--json", "--dry-run", "--hours", "400"] + args)
        self.assertEqual(code, 0, err)
        tickers = {t for i in json.loads(out)["items"] for t in i["touches"]}
        self.assertEqual(tickers, {"M&M", "TCS"})              # M&M reads nse-M_M.json
        self.assertFalse(os.path.exists(self.state))

    def test_no_tickers_is_an_error(self):
        code, _, err = run(self.base)
        self.assertEqual(code, 2)
        self.assertIn("no symbols", err)

    def test_moves(self):
        m = news.parse_chart(raw("chart-TCS.json"), "TCS")
        self.assertEqual((m["price"], m["prev_close"], m["pct"]), (2529.0, 2460.9, 2.77))
        self.assertEqual(news.to_ist(m["time"]).strftime("%H:%M"), "15:29")      # last trade before the close
        quiet = m
        self.assertNotIn("MOVING", news.render_moves([quiet])[0])
        self.assertIn("MOVING", news.render_moves([quiet], move_pct=2.0)[0])
        self.assertEqual(news.render_moves([quiet])[0].split()[:3], ["TCS", "Rs", "2,529.00"])
        loud = news.parse_chart(raw("chart-INFY.json"), "INFY")
        self.assertEqual(loud["pct"], 3.3)
        self.assertTrue(news.render_moves([loud])[0].rstrip().endswith("MOVING"))
        self.assertIn("Rs 1,130.70", news.render_moves([loud])[0])
        with self.assertRaises(news.NewsError):
            news.parse_chart(b'{"chart": {"result": null}}', "ZZZZ")
        # the move line in a real run, and no chart file offline: no move line, no error note
        code, out, _ = run(["--tickers", "INFY", "--hours", "24", "--dry-run"] + self.base)
        self.assertRegex(out, r"INFY\s+Rs 1,168\.00 \+3\.30% vs yesterday's close Rs 1,130\.70 at 15:29 IST  MOVING")
        code, out, _ = run(["--tickers", "M&M", "--hours", "400", "--dry-run"] + self.base)
        self.assertNotIn("vs yesterday's close", out)
        self.assertNotIn("note:", out)

    def test_indian_digit_grouping(self):
        self.assertEqual(news.indian(1234567.0), "12,34,567.00")
        self.assertEqual(news.indian(2529), "2,529.00")
        self.assertEqual(news.indian(715.1), "715.10")
        self.assertIn("Rs 12,345.60", news.render_moves([{"ticker": "X", "price": 12345.6, "prev_close": 12000.0,
                                                          "pct": 2.88, "time": None}])[0])

    def test_ist_has_no_daylight_saving(self):
        self.assertEqual(news.to_ist(datetime.datetime(2026, 1, 15, 15, 0, tzinfo=UTC)).hour, 20)
        self.assertEqual(news.to_ist(datetime.datetime(2026, 7, 15, 15, 0, tzinfo=UTC)).hour, 20)
        self.assertEqual(news.to_ist(datetime.datetime(2026, 10, 21, 4, 45)), datetime.datetime(2026, 10, 21, 10, 15))
        self.assertEqual(news.ist_to_aware_utc(datetime.datetime(2026, 10, 21, 10, 15)),
                         datetime.datetime(2026, 10, 21, 4, 45, tzinfo=UTC))

    def test_now_without_an_offset_is_ist(self):
        base = [a for a in self.base]
        base[base.index("--now") + 1] = "2026-10-21 17:00"
        code, out, _ = run(["--tickers", "TCS", "--hours", "24", "--dry-run", "--no-moves"] + base)
        self.assertIn("Checked 2026-10-21 17:00 IST", out)
        base[base.index("--now") + 1] = "yesterday"
        code, _, err = run(["--tickers", "TCS"] + base)
        self.assertEqual(code, 2)
        self.assertIn("--now wants an ISO time", err)

    def test_state_forgets_after_30_days(self):
        state = {"seen": {"old": "2026-08-01T00:00:00+00:00"}}
        now = news.parse_time(NOW)
        news.remember([], state, now)
        self.assertNotIn("old", state["seen"])
        self.assertEqual(state["last_check"], now.isoformat())


class Announcements(unittest.TestCase):
    """The exchange feeds: cookies, referers, refusals and the BSE fallback, without the network."""

    def setUp(self):
        self.calls = []
        self._request = news.Fetcher._request
        with open(os.path.join(DIR, "yahoo-TCS.xml"), "rb") as fh:
            self.rss = fh.read()
        with open(os.path.join(DIR, "nse-TCS.json"), "rb") as fh:
            self.nse = fh.read()
        self.now = news.parse_time(NOW)

    def tearDown(self):
        news.Fetcher._request = self._request

    def fake(self, nse_answer=None, bse_answer=None, home_answer=None):
        outer = self

        def _request(fetcher, url, referer, accept):
            outer.calls.append((url, referer, accept))
            if "nseindia.com/api/" in url:
                if isinstance(nse_answer, Exception):
                    raise nse_answer
                return nse_answer
            if url == news.NSE_HOME:
                if isinstance(home_answer, Exception):
                    raise home_answer
                return b"<html></html>"
            if "bseindia.com" in url:
                if isinstance(bse_answer, Exception):
                    raise bse_answer
                return bse_answer
            return outer.rss
        news.Fetcher._request = _request

    def test_nse_gets_a_cookie_warm_up_a_referer_and_a_date_window(self):
        self.fake(nse_answer=self.nse, home_answer=news.NewsError("HTTP 403 for https://www.nseindia.com/"))
        errors = []
        items = news.collect_announcements(news.Fetcher(pause=0), {"TCS": None, "INFY": None}, self.now, 48,
                                           errors=errors)
        self.assertEqual(errors, [])                                 # a refused home page is not an error
        home = [c for c in self.calls if c[0] == news.NSE_HOME]
        self.assertEqual(len(home), 1)                               # one warm-up for both symbols
        api = [c for c in self.calls if "nseindia.com/api/" in c[0]]
        self.assertEqual(len(api), 2)
        self.assertEqual(api[0][1], "https://www.nseindia.com/")
        self.assertIn("json", api[0][2])
        self.assertIn("symbol=INFY", api[0][0])
        self.assertIn("from_date=18-10-2026&to_date=22-10-2026", api[0][0])   # 48 h back, a day of slack each way
        self.assertEqual(len(items), 38)                             # the same fake answer for both symbols

    def test_a_refusal_is_one_plain_note_and_headlines_still_run(self):
        self.fake(nse_answer=news.NewsError("HTTP 403 for https://www.nseindia.com/api/corporate-announcements"))
        d = tempfile.mkdtemp()
        none = os.path.join(d, "none.json")
        code, out, err = run(["--tickers", "TCS", "INFY", "--hours", "400", "--dry-run", "--no-moves", "--state",
                              os.path.join(d, "s.json"), "--portfolio", none, "--watchlist", none, "--plan", none,
                              "--config", none, "--now", NOW])
        notes = [l for l in out.splitlines() if l.startswith("note:")]
        self.assertEqual(len(notes), 1)                              # once, not once per symbol
        self.assertIn("NSE announcements unavailable (HTTP 403", notes[0])
        self.assertIn("headlines and prices only", notes[0])
        self.assertIn("nseindia.com/companies-listing/corporate-filings-announcements", notes[0])
        self.assertIn("Yahoo Finance", out)                          # the headlines are there
        self.assertNotIn("NSE announcement ", out)
        self.assertEqual(code, 0)
        self.assertEqual(len([c for c in self.calls if "nseindia.com/api/" in c[0]]), 1)   # stopped asking

    def test_a_block_page_instead_of_json_is_a_plain_note(self):
        self.fake(nse_answer=b"<HTML><TITLE>Access Denied</TITLE></HTML>")
        errors = []
        items = news.collect_announcements(news.Fetcher(pause=0), {"TCS": None}, self.now, 48, errors=errors)
        self.assertEqual(items, [])
        self.assertEqual(len(errors), 1)
        self.assertIn("block page", errors[0])

    def test_bse_fallback_needs_a_scrip_code(self):
        bse = raw("bse-RELIANCE.json")
        self.fake(nse_answer=news.NewsError("HTTP 403 for x"), bse_answer=bse)
        errors = []
        items = news.collect_announcements(news.Fetcher(pause=0), {"RELIANCE": None}, self.now, 72,
                                           bse_codes={"RELIANCE": "500325"}, errors=errors)
        self.assertEqual([i["source"] for i in items], ["BSE announcement"] * 2)
        bse_calls = [c for c in self.calls if "bseindia.com" in c[0]]
        self.assertEqual(len(bse_calls), 1)
        self.assertIn("strScrip=500325", bse_calls[0][0])
        self.assertIn("strPrevDate=20261017&strScrip=500325&strSearch=P&strToDate=20261022", bse_calls[0][0])
        self.assertEqual(bse_calls[0][1], "https://www.bseindia.com/")
        self.assertEqual(len(errors), 1)                             # only the NSE refusal
        # no code: BSE is not tried, and the note says why when BSE was asked for
        self.calls[:] = []
        errors = []
        news.collect_announcements(news.Fetcher(pause=0), {"RELIANCE": None}, self.now, 72, source="bse",
                                   errors=errors)
        self.assertEqual(self.calls, [])
        self.assertIn("scrip code", errors[0])
        self.assertIn("bse_codes", errors[0])

    def test_bse_refusal_is_a_note(self):
        self.fake(nse_answer=news.NewsError("HTTP 403 for x"), bse_answer=news.NewsError("HTTP 403 for y"))
        errors = []
        news.collect_announcements(news.Fetcher(pause=0), {"500325": None}, self.now, 48, errors=errors)
        self.assertEqual(len(errors), 1)                             # a scrip code is never asked of NSE
        self.assertIn("BSE announcements unavailable (HTTP 403", errors[0])

    def test_offline_bse_file_through_the_cli(self):
        d = tempfile.mkdtemp()
        none = os.path.join(d, "none.json")
        cfg = os.path.join(d, "config.json")
        with open(cfg, "w") as fh:
            json.dump({"bse_codes": {"RELIANCE": "500325"}}, fh)
        # nse-RELIANCE.json exists offline, so NSE answers; --source bse reads bse-RELIANCE.json instead
        code, out, err = run(["--tickers", "RELIANCE", "--offline", DIR, "--source", "bse", "--hours", "72",
                              "--dry-run", "--no-moves", "--state", os.path.join(d, "s.json"), "--portfolio", none,
                              "--watchlist", none, "--plan", none, "--config", cfg, "--now", NOW])
        self.assertEqual(code, 0, err)
        self.assertIn("BSE announcement", out)
        self.assertNotIn("NSE announcement", out)
        self.assertIn("2026-10-20 16:45 IST", out)                   # BSE's wall-clock time, shown as IST

    def test_real_network_fetcher_reports_certificate_trouble(self):
        news.Fetcher._request = self._request
        f = news.Fetcher(pause=0)

        class Boom(object):
            def open(self, req, timeout=0):
                raise urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED] bad")
        f._opener = Boom()
        with self.assertRaises(news.NewsError) as cm:
            f.get("https://example.invalid/x", "x")
        self.assertIn("SSL_CERT_FILE", str(cm.exception))

    def test_offline_fetcher_reads_files(self):
        f = news.Fetcher(offline=DIR)
        self.assertEqual(f.get("ignored", "chart-TCS.json"), raw("chart-TCS.json"))
        with self.assertRaises(news.NewsError):
            f.get("ignored", "nope.json")


if __name__ == "__main__":
    unittest.main()
