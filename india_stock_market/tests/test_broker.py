"""trader-in-broker tests. The orders fixture and every price are SYNTHETIC (hand-written, illustrative).
The risk verdicts are written by the tests themselves, so this file does not depend on trader-in-risk."""
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

ticket = load("trader-in-broker", "ticket")

ORDERS_PATH = os.path.join(FIX, "trader-in-broker", "orders-reliance.json")
NOW = "2026-10-19 10:15"
TODAY = "2026-10-19"
BATCH = ["RELIANCE", "TCS", "HDFCBANK", "M&M", "BAJAJ-AUTO"]
TCS = {"exchange": "NSE", "tradingsymbol": "TCS", "transaction_type": "BUY", "quantity": 3,
       "order_type": "MARKET", "product": "MIS", "validity": "DAY"}
REL_CALL = {"variety": "regular", "exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "BUY",
            "quantity": 10, "product": "MIS", "order_type": "LIMIT", "validity": "DAY", "price": 1500.0}
REL_PLAIN = ("BUY 10 RELIANCE (NSE), limit Rs 1,500, MIS intraday, good for today / "
             "then, once it fills: SELL 10 SL stop-loss, trigger Rs 1,494, limit Rs 1,489.50 / "
             "and: SELL 10 LIMIT target Rs 1,512")


def rel(**over):
    with open(ORDERS_PATH) as fh:
        o = json.load(fh)["orders"][0]
    o.update(over)
    return o


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ticket.main(argv)
    return code, out.getvalue(), err.getvalue()


class Helpers(unittest.TestCase):
    def test_ist_clock(self):
        self.assertEqual(ticket.parse_now("2026-10-19 10:15").isoformat(), "2026-10-19T04:45:00")
        self.assertEqual(ticket.parse_now("2026-10-19T04:45:00Z").isoformat(), "2026-10-19T04:45:00")
        self.assertEqual(ticket.ist_iso(ticket.parse_now(NOW)), "2026-10-19T10:15:00+05:30")

    def test_indian_grouping(self):
        self.assertEqual(ticket.inr(1234567), "Rs 12,34,567")
        self.assertEqual(ticket.inr(1234567.5), "Rs 12,34,567.50")
        self.assertEqual(ticket.inr(999), "Rs 999")
        self.assertEqual(ticket.inr(100000), "Rs 1,00,000")

    def test_tick_rounding(self):
        self.assertEqual(ticket.tick_round(1489.53), 1489.55)
        self.assertEqual(ticket.tick_round(1489.53, "down"), 1489.5)
        self.assertEqual(ticket.tick_round(1489.51, "up"), 1489.55)
        self.assertTrue(ticket.on_tick(2913.45))
        self.assertFalse(ticket.on_tick(2913.44))

    def test_costs_follow_the_rates(self):
        # buy 10 x 1500 = 15,000; sell 10 x 1494 = 14,940 (rates as of 2026, defaults)
        c = ticket.trade_costs(15000, 14940)
        self.assertEqual(c["brokerage"], round(15000 * 0.0003 + 14940 * 0.0003, 2))
        self.assertEqual(c["stt"], round(14940 * 0.00025, 2))
        self.assertEqual(c["stamp"], round(15000 * 0.00003, 2))
        self.assertEqual(c["total"], round(sum(v for k, v in c.items() if k != "total"), 2))
        big = ticket.trade_costs(1000000, 1000000)
        self.assertEqual(big["brokerage"], 40.0)          # capped at Rs 20 per order
        self.assertEqual(ticket.trade_costs(15000, 14940, {"brokerage_pct": 0, "brokerage_flat": 0})["brokerage"], 0)


class ExplicitYes(unittest.TestCase):
    def yes(self, reply, order=TCS, batch=BATCH):
        return ticket.parse_yes(reply, order, batch)[0]

    def test_plain_yes_counts(self):
        for r in ("yes", "Yes.", "YES", "y", "yes place it", "Yes, buy it", "yes TCS", "yes 3 TCS"):
            self.assertTrue(self.yes(r), r)

    def test_anything_else_does_not(self):
        for r in ("", "sure", "ok", "okay", "go", "do it", "yeah", "yep", "absolutely", "send it",
                  "yes to all", "yes, all of them", "yes to the rest", "yes both",
                  "yes HDFCBANK", "yes M&M", "yes 30", "yes but make it 5", "yes?", "no", "not yes",
                  "yes, wait", "yes if it is under 3000"):
            self.assertFalse(self.yes(r), r)

    def test_a_stop_and_target_yes(self):
        o = rel()
        for r in ("yes", "yes 10 RELIANCE", "yes 1,494", "yes max loss 60", "yes target 1512", "yes Rs 1500"):
            self.assertTrue(self.yes(r, o, ["RELIANCE", "TCS"]), r)
        for r in ("yes 9", "yes 100 RELIANCE", "yes but stop at 1490", "yes TCS", "sure"):
            self.assertFalse(self.yes(r, o, ["RELIANCE", "TCS"]), r)


class TicketShape(unittest.TestCase):
    def test_kite_call(self):
        call = ticket.tool_input(rel())
        self.assertEqual({k: v for k, v in call.items() if k != "tag"}, REL_CALL)
        self.assertTrue(call["tag"].startswith("tin") and len(call["tag"]) <= 20)
        self.assertNotIn("plan", call)
        self.assertNotIn("stop", call)
        self.assertNotIn("why", call)

    def test_defaults_fill_in_and_numbers_are_numbers(self):
        c = ticket.tool_input({"tradingsymbol": "TCS", "transaction_type": "buy", "quantity": "3", "price": "3900.5"})
        self.assertEqual((c["variety"], c["exchange"], c["product"], c["order_type"], c["validity"],
                          c["transaction_type"], c["quantity"], c["price"]),
                         ("regular", "NSE", "MIS", "LIMIT", "DAY", "BUY", 3, 3900.5))

    def test_exit_legs(self):
        legs = ticket.exit_legs(rel())
        self.assertEqual(legs[0]["order_type"], "SL")
        self.assertEqual((legs[0]["transaction_type"], legs[0]["trigger_price"], legs[0]["price"]),
                         ("SELL", 1494.0, 1489.5))
        self.assertEqual((legs[1]["order_type"], legs[1]["price"]), ("LIMIT", 1512.0))
        short = ticket.exit_legs(rel(transaction_type="SELL", stop=1506.0, target=1488.0))
        self.assertEqual((short[0]["transaction_type"], short[0]["trigger_price"], short[0]["price"]),
                         ("BUY", 1506.0, 1510.55))
        self.assertEqual(ticket.exit_legs(TCS), [])

    def test_plain_english_and_max_loss(self):
        parts = ticket.plain_parts(rel())
        self.assertEqual(" / ".join(parts[:3]), REL_PLAIN)
        self.assertIn("not OCO", parts[3])
        self.assertEqual(ticket.max_loss(rel()), (60.0, 1494.0))
        self.assertIn("max loss about Rs 60 gross if the stop fills at 1494.00; about Rs", parts[4])
        self.assertEqual(ticket.plain(TCS), "BUY 3 TCS (NSE), market, MIS intraday, good for today")
        self.assertEqual(ticket.max_loss(dict(TCS, stop=3000)), (None, 3000.0))

    def test_fingerprint_ignores_why_plan_and_the_legs(self):
        self.assertEqual(ticket.fingerprint(rel()), ticket.fingerprint(REL_CALL))
        self.assertNotEqual(ticket.fingerprint(rel()), ticket.fingerprint(rel(quantity=11)))

    def test_warnings(self):
        self.assertEqual(ticket.order_warnings(rel()), [])
        w = " ".join(ticket.order_warnings(rel(price=1500.03, product="CNC", quantity=2.5, variety="bo")))
        for s in ("whole number", "0.05 tick", "MIS", "bracket orders are discontinued"):
            self.assertIn(s, w)

    def test_dhan_mapping(self):
        d = ticket.tool_input(rel(security_id="2885"), "dhan")
        self.assertEqual((d["securityId"], d["exchangeSegment"], d["transactionType"], d["orderType"],
                          d["productType"], d["price"]), ("2885", "NSE_EQ", "BUY", "LIMIT", "INTRADAY", 1500.0))
        self.assertIn("LOOK UP", ticket.tool_input(rel(), "dhan")["securityId"])
        sl = ticket.tool_input(ticket.exit_legs(rel())[0], "dhan")
        self.assertEqual((sl["orderType"], sl["triggerPrice"]), ("STOP_LOSS", 1494.0))


class Config(unittest.TestCase):
    def test_example_is_the_hosted_kite_mcp_without_keys(self):
        with open(os.path.join(ROOT, "trader-in-broker", "kite_mcp_config.example.json")) as fh:
            doc = json.load(fh)
        server = doc["mcpServers"]["kite"]
        self.assertIn("https://mcp.kite.trade/mcp", server["args"])
        self.assertNotIn("env", server)


class Flow(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.orders = os.path.join(self.d, "orders.json")
        shutil.copy(ORDERS_PATH, self.orders)
        self.cfg = os.path.join(self.d, "config.json")
        self.write_cfg({"broker": "zerodha", "paper": True, "budget": 100000})
        self.risk = os.path.join(self.d, "state", "risk.json")
        self.state = os.path.join(self.d, "state", "broker.json")
        self.pf = os.path.join(self.d, "portfolio.json")
        self.none = os.path.join(self.d, "none")

    def tearDown(self):
        shutil.rmtree(self.d)

    def write_cfg(self, c):
        with open(self.cfg, "w") as fh:
            json.dump(c, fh)

    def args(self, *extra, **kw):
        return list(extra) + ["--orders", self.orders, "--config", self.cfg, "--risk", self.risk,
                              "--state", self.state, "--now", kw.get("now", NOW)]

    def fake_risk(self, verdict="PASS", date=TODAY, kind="entry", reasons=()):
        """A risk.json shaped like trader-in-risk's output (hand-written)."""
        with open(self.orders) as fh:
            orders = json.load(fh)["orders"]
        res = [{"fingerprint": ticket.fingerprint(o), "verdict": verdict, "kind": kind,
                "reasons": list(reasons), "warnings": []} for o in orders]
        os.makedirs(os.path.dirname(self.risk), exist_ok=True)
        with open(self.risk, "w") as fh:
            json.dump({"date": date, "results": res}, fh)

    def state_doc(self):
        with open(self.state) as fh:
            return json.load(fh)

    def test_nothing_is_ready_before_the_risk_check(self):
        code, text, _ = run(self.args("show"))
        self.assertEqual(code, 1)
        self.assertIn("NOT READY", text)
        self.assertNotIn("Reply \"yes\"", text)
        code, _, err = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 1)
        self.assertIn("not ready", err)

    def test_the_full_flow_live(self):
        self.write_cfg({"broker": "zerodha", "paper": False, "budget": 100000})
        self.fake_risk()
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertEqual(code, 0)
        self.assertIn("ORDER 1 of 1, LIVE ACCOUNT, REAL MONEY, Zerodha Kite", text)
        for part in REL_PLAIN.split(" / "):
            self.assertIn("  " + part + "\n", text)
        self.assertIn("READY: trader-in-risk PASS", text)
        self.assertIn('"tradingsymbol": "RELIANCE"', text)
        self.assertIn('"order_type": "SL"', text)
        self.assertNotIn('"plan"', text)
        self.assertNotIn('"why"', text)
        self.assertIn("Allow once", text)

        code, text, _ = run(self.args("approve", "--index", "1", "--reply", "sure"))
        self.assertEqual(code, 1)
        self.assertIn("Not recorded", text)
        self.assertFalse(os.path.exists(self.state))

        code, text, _ = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 0)
        self.assertIn("place_order", text)
        call = json.loads(text[text.index("{"):text.rindex("}") + 1])
        self.assertEqual({k: v for k, v in call.items() if k != "tag"}, REL_CALL)
        code, _, err = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 1)
        self.assertIn("APPROVED", err)

        code, text, _ = run(self.args("result", "--index", "1", "--status", "placed", "--broker-id", "2610190001",
                                      "--filled-qty", "10", "--filled-price", "1500", "--portfolio", self.pf,
                                      now="2026-10-19 10:16"))
        self.assertEqual(code, 0)
        st = self.state_doc()
        self.assertEqual([r["status"] for r in st["orders"]], ["approved", "placed", "filled"])
        appr, plc = st["orders"][0], st["orders"][1]
        self.assertEqual((appr["reply"], appr["kind"], appr["max_loss"], appr["date"]), ("yes", "entry", 60.0, TODAY))
        self.assertEqual(appr["at"], "2026-10-19T10:15:00+05:30")
        self.assertEqual((plc["broker_order_id"], plc["max_loss"]), ("2610190001", 60.0))
        with open(self.pf) as fh:
            pf = json.load(fh)
        self.assertEqual(pf["cash"], 85000.0)
        self.assertEqual(pf["positions"][0]["shares"], 10)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("DONE: placed", text)
        code, text, _ = run(["log", "--state", self.state, "--now", NOW])
        self.assertIn("1 placed today", text)
        self.assertIn("max loss Rs 60", text)

    def test_paper_mode_is_a_dry_run(self):
        self.fake_risk()
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("PAPER / DRY RUN", text)
        self.assertIn("does not", text)
        self.assertNotIn("Allow once", text)
        code, text, _ = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 0)
        self.assertIn("Do NOT call the order tool", text)

    def test_flatten_by_the_close(self):
        self.fake_risk()
        run(self.args("approve", "--index", "1", "--reply", "yes"))
        run(self.args("result", "--index", "1", "--status", "placed", "--broker-id", "abc",
                      "--filled-qty", "10", "--filled-price", "1500", "--portfolio", self.pf))
        late = "2026-10-19 15:10"
        code, text, _ = run(["flatten", "--symbol", "RELIANCE", "--orders", self.orders, "--portfolio", self.pf,
                             "--plan", self.none, "--config", self.cfg, "--now", late])
        self.assertEqual(code, 0)
        self.assertIn("SELL 10 RELIANCE (NSE), market, MIS intraday, good for today (flat by 15:10 IST)", text)
        self.assertIn("replaced 1 earlier proposal", text)
        self.assertIn("cancel them FIRST", text)
        with open(self.orders) as fh:
            doc = json.load(fh)
        o = doc["orders"][0]
        self.assertEqual((o["transaction_type"], o["quantity"], o["order_type"], o["product"]),
                         ("SELL", 10, "MARKET", "MIS"))
        self.fake_risk(kind="exit")
        code, text, _ = run(self.args("show", now=late))
        self.assertEqual(code, 0)
        self.assertIn("READY", text)
        self.assertEqual(run(self.args("approve", "--index", "1", "--reply", "yes sell 10 RELIANCE", now=late))[0], 0)
        code, _, _ = run(self.args("result", "--index", "1", "--status", "placed", "--filled-qty", "10",
                                   "--filled-price", "1505", "--portfolio", self.pf, now="2026-10-19 15:11"))
        self.assertEqual(code, 0)
        with open(self.pf) as fh:
            pf = json.load(fh)
        self.assertEqual((pf["cash"], pf["positions"]), (100050.0, []))
        code, _, err = run(["flatten", "--symbol", "RELIANCE", "--orders", self.orders, "--portfolio", self.pf,
                            "--now", late])
        self.assertEqual(code, 1)
        self.assertIn("nothing to flatten", err)

    def test_flatten_limit_short_and_broker_qty(self):
        code, text, _ = run(["flatten", "--symbol", "m&m", "--qty", "4", "--side", "buy", "--limit", "3100.03",
                             "--orders", self.orders, "--portfolio", self.none, "--plan", self.none,
                             "--config", self.cfg, "--now", NOW])
        self.assertEqual(code, 0)
        self.assertIn("BUY 4 M&M (NSE), limit Rs 3,100.05", text)
        self.assertNotIn("Check it against the broker", text)
        self.assertEqual(run(["flatten", "--symbol", "TCS", "--qty", "0", "--orders", self.orders])[0], 1)
        self.assertEqual(run(["flatten", "--symbol", "TCS", "--qty", "2.5", "--orders", self.orders])[0], 1)

    def test_an_edited_order_is_not_ready(self):
        self.fake_risk()
        with open(self.orders) as fh:
            doc = json.load(fh)
        doc["orders"][0]["quantity"] = 11
        with open(self.orders, "w") as fh:
            json.dump(doc, fh)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertEqual(code, 1)
        self.assertIn("was not in the last risk check", text)

    def test_yesterdays_check_does_not_count(self):
        self.fake_risk(date="2026-10-16")
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("not today", text)

    def test_blocked_orders_are_never_ready(self):
        self.fake_risk("BLOCK", reasons=["window: no new entries after 14:45"])
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("BLOCKED by trader-in-risk: window: no new entries after 14:45", text)
        code, _, _ = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 1)

    def test_result_needs_an_approval_and_decline_is_logged(self):
        self.fake_risk()
        code, _, err = run(self.args("result", "--index", "1", "--status", "placed"))
        self.assertEqual(code, 1)
        self.assertIn("no yes recorded", err)
        self.assertEqual(run(self.args("decline", "--index", "1", "--reply", "no thanks"))[0], 0)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("DONE: declined", text)

    def test_dhan_tickets(self):
        self.write_cfg({"broker": "dhan", "paper": False})
        self.fake_risk()
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("Dhan", text)
        self.assertIn('"exchangeSegment": "NSE_EQ"', text)
        self.assertIn('"productType": "INTRADAY"', text)

    def test_json_output(self):
        self.fake_risk()
        code, text, _ = run(self.args("show", "--index", "1", "--json"))
        t = json.loads(text)
        self.assertEqual((code, t["ready"], t["tool"], t["max_loss"], len(t["exit_legs"])), (0, True, "place_order", 60.0, 2))

    def test_fill_sell_relieves_the_oldest_lot(self):
        pf = {"cash": 0, "positions": [{"ticker": "ITC", "shares": 3, "lots": [
            {"id": "ITC-1", "date": "2025-01-02", "shares": 2, "cost": 840.0},
            {"id": "ITC-2", "date": "2026-01-02", "shares": 1, "cost": 450.0}]}]}
        with open(self.pf, "w") as fh:
            json.dump(pf, fh)
        code, text, _ = run(["fill", "--symbol", "ITC", "--side", "sell", "--qty", "2.5", "--price", "460",
                             "--date", TODAY, "--portfolio", self.pf, "--config", self.cfg, "--state", self.state])
        self.assertEqual(code, 0)
        with open(self.pf) as fh:
            pf = json.load(fh)
        self.assertEqual(pf["cash"], 1150.0)
        lots = pf["positions"][0]["lots"]
        self.assertEqual([l["id"] for l in lots], ["ITC-2"])
        self.assertEqual((lots[0]["shares"], lots[0]["cost"]), (0.5, 225.0))
        self.assertEqual(self.state_doc()["orders"][-1]["status"], "filled")
        code, _, err = run(["fill", "--symbol", "ITC", "--side", "sell", "--qty", "5", "--price", "460",
                            "--portfolio", self.pf, "--config", self.cfg, "--state", self.state])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
