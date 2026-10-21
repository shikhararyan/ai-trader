"""trader-in-bigmoney tests.

REAL fixtures (saved from NSE on 2026-10-21): bulk.csv (126 bulk deals of 19-OCT-2026), block.csv (its real
content is "NO RECORDS"), largedeal.json (the snapshot API, with 2 block deals dated 15-Oct-2026),
pit-RELIANCE.json (the PIT API for RELIANCE, 20 rows, newest filed 18-Feb-2026), pit-SBIN.json (a real empty reply).
SYNTHETIC: every row built inside a test (the promoter market-purchase PIT row, the failing-source stand-ins)
is hand-written and labelled as such there."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

bm = load("trader-in-bigmoney", "bigmoney")
DIR = os.path.join(FIX, "trader-in-bigmoney")
TODAY = "2026-10-21"


def read(name):
    with open(os.path.join(DIR, name), encoding="utf-8") as fh:
        return fh.read()


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = bm.main(args)
    return code, out.getvalue(), err.getvalue()


class Helpers(unittest.TestCase):
    def test_dates(self):
        self.assertEqual(bm.to_iso("19-OCT-2026"), "2026-10-19")
        self.assertEqual(bm.to_iso("18-Feb-2026 19:06"), "2026-02-18")
        self.assertIsNone(bm.to_iso("2026-10-19"))
        self.assertIsNone(bm.to_iso("31-FEB-2026"))

    def test_indian_numbers(self):
        self.assertEqual(bm.n_in(20843377), "2,08,43,377")
        self.assertEqual(bm.n_in(999), "999")
        self.assertEqual(bm.rs(3750000000), "Rs 375 Cr")
        self.assertEqual(bm.rs(990000000), "Rs 99.0 Cr")
        self.assertEqual(bm.rs(3290000), "Rs 32.9 lakh")
        self.assertEqual(bm.rs(1.3e12), "Rs 1,30,000 Cr")


class BulkAndBlock(unittest.TestCase):
    def test_bulk_csv(self):
        deals = bm.parse_csv(read("bulk.csv"), "bulk")
        self.assertEqual(len(deals), 126)
        d = deals[0]
        self.assertEqual((d["date"], d["symbol"], d["side"], d["qty"], d["price"]),
                         ("2026-10-19", "COMFINTE", "BUY", 1765231, 9.22))
        self.assertEqual(d["value"], round(1765231 * 9.22, 2))
        self.assertEqual(d["remarks"], "")

    def test_no_records_is_empty_not_an_error(self):
        self.assertEqual(bm.parse_csv(read("block.csv"), "block"), [])

    def test_unknown_layout_is_refused(self):
        with self.assertRaises(bm.BigError):
            bm.parse_csv("a,b,c\n1,2,3\n", "bulk")

    def test_snapshot_has_bulk_and_block(self):
        bulk, block = bm.parse_snapshot(read("largedeal.json"))
        self.assertEqual((len(bulk), len(block)), (126, 2))
        self.assertEqual((block[0]["symbol"], block[0]["date"], block[0]["qty"]), ("ETERNAL", "2026-10-15", 5337584))

    def test_flags_find_a_cross_and_a_round_trip(self):
        _, block = bm.parse_snapshot(read("largedeal.json"))
        bm.flags(block)
        self.assertTrue(any("likely a cross" in f for f in block[0]["flags"]))
        rows = [  # SYNTHETIC: one client on both sides of one stock
            bm.deal("bulk", "19-OCT-2026", "XYZ", "Xyz Ltd", "ACME TRADING", "BUY", "1000", "10", "-"),
            bm.deal("bulk", "19-OCT-2026", "XYZ", "Xyz Ltd", "ACME TRADING", "SELL", "900", "10.2", "-"),
            bm.deal("bulk", "19-OCT-2026", "XYZ", "Xyz Ltd", "A FUND", "BUY", "500", "10.1", "-")]
        bm.flags(rows)
        self.assertIn("same client bought and sold", rows[0]["flags"][0])
        self.assertEqual(rows[2]["flags"], [])

    def test_select(self):
        deals = bm.flags(bm.parse_csv(read("bulk.csv"), "bulk"))
        big = bm.select(deals, min_value_cr=20)
        self.assertTrue(all(d["value"] >= 20e7 for d in big))
        self.assertEqual(big[0]["symbol"], "PCJEWELLER")
        only = bm.select(deals, symbol="justdial", side="SELL", watch={"JUSTDIAL"})
        self.assertTrue(only and all(d["symbol"] == "JUSTDIAL" and d["side"] == "SELL" and d["watched"] for d in only))


class Insider(unittest.TestCase):
    def test_pit_rows(self):
        rows = bm.parse_pit(read("pit-RELIANCE.json"))
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[0]["filed"], "2026-02-18")
        r = next(x for x in rows if x["person"] == "Shaila Narayan")
        self.assertEqual((r["category"], r["transaction"], r["mode"], r["qty"], r["value"]),
                         ("Immediate relative", "Buy", "Off Market", 3120, 4430088.0))
        self.assertEqual((r["trade_to"], r["lag_days"]), ("2026-02-13", 5))
        self.assertFalse(r["market"])
        self.assertTrue(r["xbrl"].startswith("https://nsearchives.nseindia.com/"))

    def test_only_market_trades_count_as_a_view(self):
        real = bm.parse_pit(read("pit-RELIANCE.json"))
        s = bm.insider_summary(real)
        self.assertEqual(s["market_buys"] + s["market_sells"] + s["other"], 20)
        synthetic = [  # SYNTHETIC rows in the shape NSE uses: a promoter market buy and a director market sale
            {"symbol": "XYZ", "company": "Xyz Ltd", "person": "A Promoter", "category": "Promoter", "mode": "Market Purchase",
             "transaction": "Buy", "market": True, "derivative": False, "value": 5e7},
            {"symbol": "XYZ", "company": "Xyz Ltd", "person": "A Director", "category": "Director", "mode": "Market Sale",
             "transaction": "Sell", "market": True, "derivative": False, "value": 2e7},
            {"symbol": "XYZ", "company": "Xyz Ltd", "person": "A Relative", "category": "Immediate relative", "mode": "Gift",
             "transaction": "Sell", "market": False, "derivative": False, "value": 9e7}]
        s = bm.insider_summary(synthetic)
        self.assertEqual((s["market_buy_value"], s["market_sell_value"], s["other"]), (5e7, 2e7, 1))
        self.assertEqual(s["by_category"]["Promoter"], {"buy": 5e7, "sell": 0.0})

    def test_empty_reply(self):
        self.assertEqual(bm.parse_pit(read("pit-SBIN.json")), [])
        with self.assertRaises(bm.BigError):
            bm.parse_pit("<html>blocked</html>")


class Sources(unittest.TestCase):
    class Args(object):
        date_from = date_to = None

    class Dead(object):
        """SYNTHETIC stand-in for an Http that cannot reach anything."""
        def static(self, url, name):
            raise bm.BigError("HTTP 403 from nsearchives.nseindia.com")

        def api(self, url, name):
            raise bm.BigError("HTTP 503 from www.nseindia.com")

    class StaticOnly(object):
        def __init__(self, offline_http):
            self.h = offline_http

        def static(self, url, name):
            return self.h.static(url, name)

        def api(self, url, name):
            raise bm.BigError("HTTP 503 from www.nseindia.com")

    def test_everything_down_degrades_to_notes(self):
        deals, notes = bm.load_deals(self.Dead(), "bulk", self.Args())
        self.assertEqual(deals, [])
        self.assertTrue(any("static bulk.csv failed" in n for n in notes))
        self.assertTrue(any("snapshot API failed" in n for n in notes))

    def test_block_falls_back_to_the_snapshot(self):
        deals, notes = bm.load_deals(bm.Http(DIR), "block", self.Args())
        self.assertEqual(len(deals), 2)
        self.assertTrue(any("no records for the latest session" in n for n in notes))

    def test_a_date_range_that_cannot_be_fetched_says_so(self):
        a = self.Args()
        a.date_from, a.date_to = "01-10-2026", "20-10-2026"
        deals, notes = bm.load_deals(self.StaticOnly(bm.Http(DIR)), "bulk", a)
        self.assertEqual(len(deals), 126)
        self.assertTrue(any("historical report endpoint is not reachable" in n for n in notes))


class Cli(unittest.TestCase):
    def test_bulk(self):
        code, text, err = run(["bulk", "--offline", DIR, "--min-value-cr", "100", "--today", TODAY])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Bulk deals on NSE, 2026-10-19", text)
        self.assertIn("20,84,33,777 sh", text)
        self.assertIn("public disclosures, not inside information", text)

    def test_block_json(self):
        code, text, _ = run(["block", "--offline", DIR, "--json"])
        doc = json.loads(text)
        self.assertEqual((code, doc["kind"], len(doc["deals"])), (0, "block", 2))

    def test_symbol_with_nothing(self):
        code, text, _ = run(["bulk", "--offline", DIR, "--symbol", "SBIN"])
        self.assertEqual(code, 1)
        self.assertIn("No bulk deals found for SBIN", text)

    def test_index(self):
        code, text, _ = run(["index", "--offline", DIR, "--limit", "3"])
        self.assertEqual(code, 0)
        self.assertIn("bulk deal rows: 126   block deal rows: 2", text)
        self.assertIn("PCJEWELLER", text)

    def test_insider(self):
        code, text, err = run(["insider", "--symbol", "RELIANCE", "--offline", DIR, "--days", "400", "--today", TODAY])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("SEBI PIT insider/promoter disclosures, RELIANCE, 4 rows", text)
        self.assertIn("newest filing here is dated 2026-02-18", text)
        self.assertIn("PIT Regulations (2015)", text)
        self.assertIn("Rs 10 lakh", text)
        code, text, _ = run(["insider", "--symbol", "SBIN", "--offline", DIR, "--today", TODAY])
        self.assertEqual(code, 1)
        self.assertIn("No insider (SEBI PIT) disclosures found for SBIN", text)

    def test_insider_needs_a_symbol(self):
        code, _, err = run(["insider", "--offline", DIR])
        self.assertEqual(code, 2)
        self.assertIn("say which stock", err)

    def test_new_alerts_once(self):
        with tempfile.TemporaryDirectory() as d:
            st = os.path.join(d, "state", "bigmoney.json")
            code, text, _ = run(["new", "--offline", DIR, "--state", st, "--min-value-cr", "100", "--portfolio", os.path.join(d, "x")])
            self.assertEqual(code, 0)
            self.assertIn("NEW bulk/block deals", text)
            code, text, _ = run(["new", "--offline", DIR, "--state", st, "--min-value-cr", "100"])
            self.assertEqual(code, 1)
            self.assertIn("Nothing new", text)

    def test_watchlist_marks_your_stocks(self):
        with tempfile.TemporaryDirectory() as d:
            pf = os.path.join(d, "portfolio.json")
            with open(pf, "w") as fh:
                json.dump({"positions": [{"ticker": "JUSTDIAL", "shares": 1}]}, fh)
            code, text, _ = run(["bulk", "--offline", DIR, "--symbol", "JUSTDIAL", "--portfolio", pf])
            self.assertIn("[on your list]", text)

    def test_help_and_no_command(self):
        self.assertEqual(run([])[0], 2)


if __name__ == "__main__":
    unittest.main()
