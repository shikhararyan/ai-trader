"""trader-in-analyst tests. The Screener HTML fixtures are EXCERPTS of real screener.in pages saved on 2026-10-21
(title, top ratios and quarterly table only); yahoo-RELIANCE.json is the real Yahoo reply. The standalone-fallback
and 404 cases are built in the tests from those pages (marked synthetic)."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

facts = load("trader-in-analyst", "facts")
DIR = os.path.join(FIX, "trader-in-analyst")
TODAY = "2026-10-21"


def page(sym):
    with open(os.path.join(DIR, "screener-%s-consolidated.html" % sym), encoding="utf-8") as fh:
        return fh.read()


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = facts.main(args)
    return code, out.getvalue(), err.getvalue()


class Parsing(unittest.TestCase):
    def test_number(self):
        self.assertEqual(facts.number("3,09,468"), 309468.0)
        self.assertEqual(facts.number("17%"), 17.0)
        self.assertEqual(facts.number("-12.5"), -12.5)
        self.assertIsNone(facts.number(""))
        self.assertIsNone(facts.number("n/a"))

    def test_reliance_table(self):
        p = facts.parse_screener(page("RELIANCE"))
        self.assertEqual(p["name"], "Reliance Industries Ltd")
        self.assertEqual(p["basis"], "consolidated")
        self.assertEqual(p["dates"][-1], "2026-06-30")
        self.assertEqual(p["rows"]["Sales"][-1], 309468.0)
        self.assertEqual(p["rows"]["Sales"][-2], 294059.0)
        self.assertIn("Net Profit", p["rows"])
        self.assertEqual(p["ratios"]["Stock P/E"], "21.8")
        self.assertEqual(len(p["rows"]["Sales"]), len(p["dates"]))

    def test_a_page_without_the_table_fails_in_one_line(self):
        with self.assertRaises(facts.FactsError) as cm:
            facts.parse_screener("<html><body><h1>Maintenance</h1></body></html>")
        self.assertIn("no quarterly results table", str(cm.exception))

    def test_fiscal_labels(self):
        self.assertEqual(facts.fiscal_label("2026-06-30"), "Q1 FY27")
        self.assertEqual(facts.fiscal_label("2026-03-31"), "Q4 FY26")
        self.assertEqual(facts.fiscal_label("2025-12-31"), "Q3 FY26")

    def test_growth_needs_a_positive_base(self):
        self.assertEqual(facts.pct(110, 100), 10.0)
        self.assertIsNone(facts.pct(50, -10))
        self.assertIsNone(facts.pct(50, 0))
        self.assertIsNone(facts.pct(None, 10))

    def test_indian_grouping(self):
        self.assertEqual(facts.crore(309468), "Rs 3,09,468 Cr")
        self.assertEqual(facts.crore(12.34), "Rs 12.3 Cr")
        self.assertEqual(facts.crore(-1500), "-Rs 1,500 Cr")


class Reliance(unittest.TestCase):
    def setUp(self):
        self.r = facts.analyse(facts.parse_screener(page("RELIANCE")), quarters=6)

    def test_latest_quarter(self):
        q = self.r["rows"][0]
        self.assertEqual((q["end"], q["fiscal"]), ("2026-06-30", "Q1 FY27"))
        self.assertEqual((q["revenue"], q["net_profit"], q["eps"]), (309468.0, 23196.0, 15.48))
        self.assertEqual(q["revenue_yoy"], 27.0)        # vs 243,632
        self.assertEqual(q["revenue_qoq"], 5.2)         # vs 294,059
        self.assertEqual(q["net_profit_yoy"], -24.6)    # vs 30,783
        self.assertEqual(q["eps_yoy"], -22.4)           # vs 19.95
        self.assertEqual(q["operating_margin"], 15.4)
        self.assertEqual(q["net_margin"], 7.5)

    def test_trailing_four_quarters(self):
        self.assertEqual(self.r["ttm"]["revenue"], 294059 + 264905 + 254623 + 309468)
        self.assertEqual(self.r["ttm"]["eps"], round(12.54 + 13.78 + 13.42 + 15.48, 2))

    def test_what_changed_in_words(self):
        lines = facts.changes(self.r)
        self.assertIn("Quarter ending 2026-06-30 (Q1 FY27): sales Rs 3,09,468 Cr (+27.0% vs a year earlier, +5.2% "
                      "vs the quarter before), net profit Rs 23,196 Cr (-24.6% YoY, +12.7% QoQ), EPS Rs 15.48 "
                      "(-22.4% YoY).", lines[0])
        self.assertTrue(any(l.startswith("Operating margin 15.4% (+0.4 points") for l in lines))
        self.assertFalse(any("Bank/NBFC" in l for l in lines))

    def test_staleness(self):
        self.assertIsNone(facts.stale_note(self.r, facts._date("2026-10-21")))
        note = facts.stale_note(self.r, facts._date("2027-01-15"))
        self.assertIn("Newer results are probably filed", note)
        self.assertIn("nseindia.com", note)


class Bank(unittest.TestCase):
    def test_bank_rows_and_warning(self):
        p = facts.parse_screener(page("HDFCBANK"))
        self.assertIn("Revenue", p["rows"])
        self.assertIn("Financing Profit", p["rows"])
        r = facts.analyse(p)
        self.assertTrue(r["bank"])
        self.assertEqual(r["rows"][0]["end"], "2026-09-30")
        self.assertEqual(r["rows"][0]["fiscal"], "Q2 FY27")
        self.assertIsNone(r["rows"][0]["operating_margin"])
        lines = facts.changes(r)
        self.assertIn(": revenue Rs", lines[0])
        self.assertTrue(any("no operating margin is shown" in l for l in lines))


class Yahoo(unittest.TestCase):
    def test_gaps_and_yoy(self):
        with open(os.path.join(DIR, "yahoo-RELIANCE.json"), encoding="utf-8") as fh:
            p = facts.parse_yahoo(fh.read())
        self.assertNotIn("2025-09-30", p["quarters"])        # Yahoo skips a quarter: we do not invent it
        r = facts.analyse(p, quarters=5)
        top = r["rows"][0]
        self.assertEqual((top["end"], top["revenue"], top["eps"]), ("2026-06-30", 309468.0, 15.48))
        self.assertEqual(top["revenue_qoq"], 5.2)
        self.assertEqual(r["ttm"], {})                        # no four consecutive quarters: no TTM
        gap = next(x for x in r["rows"] if x["end"] == "2025-12-31")
        self.assertFalse(gap["has_prev"])
        self.assertIsNone(gap["revenue_qoq"])

    def test_non_inr_is_refused(self):
        doc = {"timeseries": {"result": [{"meta": {"type": ["quarterlyTotalRevenue"]}, "quarterlyTotalRevenue": [
            {"asOfDate": "2026-06-30", "periodType": "3M", "currencyCode": "USD", "reportedValue": {"raw": 5e9}}]}]}}
        with self.assertRaises(facts.FactsError) as cm:
            facts.parse_yahoo(json.dumps(doc))
        self.assertIn("USD", str(cm.exception))


class Fallbacks(unittest.TestCase):
    class Fake(object):
        """Fetcher stand-in. SYNTHETIC wiring over the real fixtures: consolidated 404s, standalone serves a copy
        of the page relabelled 'Standalone' (not real standalone numbers)."""
        def __init__(self, consolidated=None, standalone=None, yahoo=None):
            self.pages, self.asked = {"consolidated/": consolidated, "": standalone}, []
            self.yahoo = yahoo

        def get(self, url, name):
            self.asked.append(url)
            if "yahoo" in url:
                if self.yahoo is None:
                    raise facts.NotFound("404")
                return self.yahoo
            body = self.pages["consolidated/" if url.endswith("consolidated/") else ""]
            if body is None:
                raise facts.NotFound("404")
            return body

    def test_consolidated_missing_uses_standalone(self):
        html = page("RELIANCE").replace("Consolidated", "Standalone")
        f = self.Fake(standalone=html)
        parsed, links, notes = facts.load_company("RELIANCE", f)
        self.assertEqual(parsed["basis"], "standalone")
        self.assertTrue(any("no consolidated page" in n for n in notes))
        self.assertEqual(f.asked[0], "https://www.screener.in/company/RELIANCE/consolidated/")

    def test_broken_screener_falls_back_to_yahoo(self):
        with open(os.path.join(DIR, "yahoo-RELIANCE.json"), encoding="utf-8") as fh:
            y = fh.read()
        f = self.Fake(consolidated="<html>layout changed</html>", standalone="<html>layout changed</html>", yahoo=y)
        parsed, links, notes = facts.load_company("RELIANCE", f)
        self.assertIn("Yahoo", parsed["source"])
        self.assertTrue(any("fell back to Yahoo" in n for n in notes))

    def test_everything_fails_in_one_line(self):
        f = self.Fake()
        with self.assertRaises(facts.FactsError) as cm:
            facts.load_company("NOSUCH", f)
        self.assertIn("Screener consolidated: no page", str(cm.exception))
        self.assertIn("Yahoo", str(cm.exception))

    def test_symbols_with_ampersand_are_escaped(self):
        f = self.Fake(consolidated=page("RELIANCE"))
        facts.load_company("M&M", f)
        self.assertEqual(f.asked[0], "https://www.screener.in/company/M%26M/consolidated/")


class Cli(unittest.TestCase):
    def test_table_and_metrics(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "metrics.json")
            code, text, err = run(["RELIANCE", "TCS", "--offline", DIR, "--today", TODAY, "--metrics", out])
            self.assertEqual((code, err), (0, ""))
            self.assertIn("Reliance Industries Ltd (RELIANCE)", text)
            self.assertIn("Q1 FY27", text)
            self.assertIn("3,09,468", text)
            self.assertIn("Limits: unofficial free source", text)
            with open(out) as fh:
                doc = json.load(fh)
            self.assertEqual([c["symbol"] for c in doc["companies"]], ["RELIANCE", "TCS"])
            row = doc["companies"][0]
            self.assertEqual((row["period_end"], row["revenue_growth_yoy"]), ("2026-06-30", 27.0))

    def test_json_and_failures(self):
        code, text, _ = run(["RELIANCE", "--offline", DIR, "--today", TODAY, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)[0]["result"]["rows"][0]["revenue"], 309468.0)
        code, _, err = run(["NOSUCH", "--offline", DIR])
        self.assertEqual(code, 2)
        self.assertIn("facts: NOSUCH:", err)
        self.assertEqual(run([])[0], 2)


if __name__ == "__main__":
    unittest.main()
