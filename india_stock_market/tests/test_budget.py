import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

size = load("trader-in-budget", "size")

CFG = os.path.join(ROOT, "trader-in-budget", "config.example.json")
PLAN = os.path.join(FIX, "trader-in-budget", "plan-reliance.json")
PRICES_FILE = os.path.join(FIX, "trader-in-budget", "prices-2026-10-21.json")
TARGETS = os.path.join(ROOT, "trader-in-budget", "targets.example.json")
NOW = "2026-10-19 09:55"
TODAY = "2026-10-19"
# The plan (RELIANCE, 2026-10-19: entry 1227.80, stop 1215.35, target 1240.25) was computed from the real
# RELIANCE.NS 5-minute bars saved for trader-in-timemachine. Prices in PRICES_FILE are real Yahoo closes of
# 2026-10-21. The weights in targets.example.json are ILLUSTRATIVE, made up, not a recommendation.
PRICES = {"RELIANCE": 1209.0, "HDFCBANK": 706.95, "TCS": 2529.0, "ITC": 262.0, "SBIN": 963.0}
# the example config, key for key
CONTRACT_CFG = {
    "budget": 100000, "cash_buffer_pct": 10, "max_position_pct": 75, "max_order_inr": 80000, "min_order_inr": 500,
    "max_loss_per_trade_inr": 500, "max_daily_loss_inr": 1500, "max_trades_per_day": 3, "max_orders_per_day": 10,
    "min_reward_risk": 1.0, "min_net_reward_risk": 0.8, "require_stop": True,
    "no_entries_before": "09:20", "no_entries_after": "14:45", "flat_by": "15:10",
    "exchange": "NSE", "product": "MIS", "intraday_only": True, "mis_leverage": 1,
    "stop_order_type": "SL-M", "sl_limit_buffer_pct": 0.25, "price_band_pct": None,
    "broker": "zerodha", "paper": True, "blocked": [], "allow_fno": False, "allow_short": False,
    "costs": {"brokerage_flat": 20, "brokerage_pct": 0.03, "stt_sell_pct": 0.025, "exchange_txn_pct": 0.00297,
              "exchange_txn_pct_bse": 0.00375, "sebi_pct": 0.0001, "gst_pct": 18, "stamp_buy_pct": 0.003},
}
# rules for the weights mode tests
V1 = {"budget": 100000, "cash_buffer_pct": 10, "max_position_pct": 25, "max_order_inr": 80000,
      "min_order_inr": 500, "paper": True, "blocked": []}


def cfg(**over):
    with open(CFG) as fh:
        c = json.load(fh)
    c.update(over)
    return c


def v1(**over):
    c = dict(V1)
    c.update(over)
    return c


def plan(**over):
    with open(PLAN) as fh:
        p = json.load(fh)
    p.update(over)
    return p


def rows(path):
    with open(path) as fh:
        return size.parse_weights(json.load(fh))


def inr(result):
    return {p["ticker"]: p["inr"] for p in result["positions"]}


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = size.main(argv)
    return code, out.getvalue(), err.getvalue()


def prices_doc(price, quote_time="2026-10-19T04:25:13Z"):
    return {"as_of": quote_time, "source": "yahoo", "prices": {"RELIANCE": price},
            "detail": {"RELIANCE": {"time": quote_time, "source": "yahoo"}}}


class TheReel(unittest.TestCase):
    """Rs 1,00,000, 10% buffer, Rs 500 max loss, RELIANCE risk 12.45 -> 40 shares, Rs 49,112, gross loss Rs 498."""

    def test_config_example_is_the_contract(self):
        with open(CFG) as fh:
            self.assertEqual(json.load(fh), CONTRACT_CFG)
        # every default the script falls back on is in the example file too
        self.assertEqual({k for k in size.DEFAULTS if k != "budget"} | {"budget", "costs"}, set(CONTRACT_CFG))

    def test_reliance_is_40_shares_bound_by_the_max_loss(self):
        s = size.size_trade(plan(), cfg(), today=TODAY)
        self.assertEqual(s["qty"], 40)
        self.assertEqual(s["bound_by"], "max loss")
        self.assertEqual(s["risk_per_share"], 12.45)
        self.assertEqual(s["cost"], 49112.0)
        self.assertEqual(s["max_loss"], 498.0)
        self.assertEqual(s["reward_risk"], 1.0)
        self.assertEqual(s["cash_buffer"], 10000)
        self.assertEqual([(l["name"], l["shares"]) for l in s["limits"]],
                         [("max loss", 40), ("position cap", 61), ("max order", 65), ("cash", 73)])
        self.assertEqual([l["name"] for l in s["limits"] if l["binds"]], ["max loss"])
        self.assertIsNone(s["refusal"])
        self.assertEqual((s["exchange"], s["product"], s["mis_leverage"]), ("NSE", "MIS", 1.0))
        self.assertEqual(s["margin_required"], 49112.0)

    def test_costs_are_itemised_and_add_up(self):
        s = size.size_trade(plan(), cfg(), today=TODAY)
        t, st = s["costs_at_target"], s["costs_at_stop"]
        # 40 x 1227.80 = 49,112 bought; sold at 1240.25 = 49,610 (target) or 1215.35 = 48,614 (stop)
        self.assertEqual(t, {"brokerage": 29.62, "stt": 12.4, "exchange": 2.93, "sebi": 0.1, "gst": 5.88,
                             "stamp": 1.47, "total": 52.4})
        self.assertEqual(st, {"brokerage": 29.32, "stt": 12.15, "exchange": 2.9, "sebi": 0.1, "gst": 5.82,
                              "stamp": 1.47, "total": 51.76})
        for c in (t, st):
            self.assertAlmostEqual(sum(v for k, v in c.items() if k != "total"), c["total"], delta=0.03)
        self.assertEqual((s["max_loss"], s["max_loss_incl_costs"]), (498.0, 549.76))
        self.assertEqual((s["max_profit"], s["profit_after_costs"]), (498.0, 445.6))
        self.assertEqual(s["net_reward_risk"], 0.81)

    def test_the_cost_function_by_hand(self):
        # 100 shares bought at 1,000 and sold at 1,010: buy 1,00,000 / sell 1,01,000
        c = size.trade_costs(1000.0, 1010.0, 100)
        self.assertEqual(c["brokerage"], 40.0)         # 0.03 % of 1,00,000 is 30, capped at Rs 20, twice
        self.assertEqual(c["stt"], 25.25)              # 0.025 % of the sell side only
        self.assertEqual(c["exchange"], 5.97)          # 0.00297 % of 2,01,000
        self.assertEqual(c["sebi"], 0.2)               # Rs 10 a crore
        self.assertEqual(c["stamp"], 3.0)              # 0.003 % of the buy side only
        self.assertEqual(c["gst"], 8.31)               # 18 % of (40 + 5.97 + 0.201)
        self.assertEqual(c["total"], 82.73)
        small = size.trade_costs(100.0, 100.0, 10)     # Rs 1,000 a leg: 0.03 % is Rs 0.30 each, under the cap
        self.assertEqual(small["brokerage"], 0.6)
        bse = size.trade_costs(1000.0, 1000.0, 100, exchange="BSE")
        self.assertGreater(bse["exchange"], size.trade_costs(1000.0, 1000.0, 100)["exchange"])
        free = size.trade_costs(1000.0, 1000.0, 100, {"brokerage_flat": 0, "stt_sell_pct": 0})
        self.assertEqual((free["brokerage"], free["stt"]), (0.0, 0.0))

    def test_the_order(self):
        o = size.bracket_order(size.size_trade(plan(), cfg(), today=TODAY))
        why, costs = o.pop("why"), o.pop("costs")
        self.assertEqual(o, {
            "exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "BUY", "quantity": 40,
            "product": "MIS", "order_type": "MARKET", "validity": "DAY", "variety": "regular", "tag": "traderin",
            "stop_loss_order_type": "SL-M", "stop_loss_trigger_price": 1215.35, "target_price": 1240.25,
            "exit_transaction_type": "SELL",
            "plan": {"entry": 1227.8, "stop": 1215.35, "target": 1240.25, "risk_per_share": 12.45,
                     "max_loss": 498.0, "max_loss_incl_costs": 549.76, "reward_risk": 1.0, "net_reward_risk": 0.81,
                     "setup": "orb", "entry_time": "9:50 AM", "flat_by": "15:10", "price_band_pct": None,
                     "mis_leverage": 1.0, "margin_required": 49112.0}})
        self.assertIn("bound by your Rs 500 max loss", why)
        self.assertIn("Rs 498 gross at the stop, Rs 549.76 with costs", why)
        self.assertEqual(costs["at_target"]["total"], 52.4)
        self.assertEqual(costs["at_stop"]["stt"], 12.15)
        self.assertEqual(costs["currency"], "INR")
        self.assertIn("contract note", costs["note"])

    def test_the_fixture_orders_file_is_what_it_writes(self):
        with open(os.path.join(FIX, "trader-in-risk", "orders-reliance.json")) as fh:
            fixture = json.load(fh)["orders"][0]
        self.assertEqual(size.bracket_order(size.size_trade(plan(), cfg(), today=TODAY)), fixture)

    def test_a_limit_order(self):
        o = size.bracket_order(size.size_trade(plan(), cfg(), limit=1227.80, today=TODAY))
        self.assertEqual((o["order_type"], o["price"], o["quantity"]), ("LIMIT", 1227.8, 40))
        s = size.size_trade(plan(), cfg(), limit=1226.00, today=TODAY)
        self.assertEqual((s["risk_per_share"], s["qty"], s["max_loss"]), (10.65, 46, 489.9))
        self.assertEqual(size.bracket_order(s)["price"], 1226.0)

    def test_prices_round_to_the_tick(self):
        s = size.size_trade(plan(), cfg(), limit=1227.83, today=TODAY)
        self.assertEqual(s["entry"], 1227.85)                      # the entry: nearest tick
        s = size.size_trade(plan(stop=1215.37, target=1240.22), cfg(), today=TODAY)
        self.assertEqual(s["stop"], 1215.35)                       # a buy's stop: down, away from the entry
        self.assertEqual(s["target"], 1240.2)                      # the target: toward the entry
        self.assertEqual(s["risk_per_share"], 12.45)
        for x in (s["entry"], s["stop"], s["target"]):
            self.assertAlmostEqual(round(x / 0.05) * 0.05, x, places=6)
        self.assertEqual((size.tick_round(1227.825), size.tick_down(1215.349), size.tick_up(1215.351)),
                         (1227.85, 1215.3, 1215.4))
        self.assertEqual(size.tick_down(1207.2999877929688), 1207.3)     # a float32 quote is on the tick

    def test_an_sl_stop_gets_a_limit_below_the_trigger(self):
        o = size.bracket_order(size.size_trade(plan(), cfg(stop_order_type="SL"), today=TODAY))
        self.assertEqual((o["stop_loss_order_type"], o["stop_loss_trigger_price"]), ("SL", 1215.35))
        self.assertEqual(o["stop_loss_price"], 1212.3)             # 0.25 % under the trigger, on the tick

    def test_cli_writes_one_order(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "trader-in", "orders.json")
            code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", os.path.join(d, "none"),
                                 "--now", NOW, "--write", out])
            self.assertEqual(code, 0)
            self.assertIn("Size: 40 shares of RELIANCE = Rs 49,112 at 1227.80", text)
            self.assertIn("40 x 12.45 = Rs 498", text)
            self.assertIn("Rs 549.76", text)
            self.assertIn("<- binds", text)
            for label in ("brokerage", "STT (sell side)", "exchange charge", "SEBI fee", "GST on fees",
                          "stamp duty (buy)", "total"):
                self.assertIn(label, text)
            self.assertIn("Rs 1,00,000", text)                     # Indian digit grouping
            self.assertIn("contract note", text)
            self.assertIn("no leverage", text)
            self.assertIn("not financial advice", text)
            self.assertNotIn("$", text)
            with open(out) as fh:
                doc = json.load(fh)
            self.assertEqual(doc["status"], "proposed")
            self.assertEqual((doc["currency"], doc["broker"], doc["created_by"]), ("INR", "zerodha", "trader-in-budget"))
            self.assertIs(doc["paper"], True)
            self.assertEqual(doc["created_at"], "2026-10-19T04:25:00Z")      # 09:55 IST
            self.assertEqual(len(doc["orders"]), 1)
            self.assertEqual(doc["orders"][0]["plan"]["max_loss"], 498.0)
            self.assertEqual(doc["orders"][0]["costs"]["at_target"]["total"], 52.4)

    def test_cli_json_and_limit(self):
        code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", "/nonexistent", "--now", NOW,
                             "--limit", "--json"])
        self.assertEqual(code, 0)
        out = json.loads(text)
        self.assertEqual(out["sizing"]["qty"], 40)
        self.assertEqual(out["orders"][0]["price"], 1227.8)
        self.assertEqual(out["sizing"]["costs_at_target"]["brokerage"], 29.62)


class PlanRules(unittest.TestCase):
    def test_zero_shares_is_a_plain_refusal(self):
        s = size.size_trade(plan(stop=1200.0), cfg(max_loss_per_trade_inr=20), today=TODAY)
        self.assertEqual(s["qty"], 0)
        self.assertIn("more than your Rs 20 max loss per trade", s["refusal"])
        self.assertIsNone(size.bracket_order(s))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "plan.json")
            with open(p, "w") as fh:
                json.dump(plan(stop=1200.0), fh)
            c = os.path.join(d, "config.json")
            with open(c, "w") as fh:
                json.dump(cfg(max_loss_per_trade_inr=20), fh)
            out = os.path.join(d, "orders.json")
            code, text, _ = run(["--plan", p, "--config", c, "--portfolio", os.path.join(d, "none"),
                                 "--now", NOW, "--write", out])
            self.assertEqual(code, 1)
            self.assertIn("No order:", text)
            self.assertFalse(os.path.exists(out))

    def test_each_limit_can_bind(self):
        self.assertEqual(size.size_trade(plan(), cfg(max_order_inr=20000), today=TODAY)["bound_by"], "max order")
        s = size.size_trade(plan(), cfg(max_position_pct=20), today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"]), (16, "position cap"))
        s = size.size_trade(plan(), cfg(), cash=15000, today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"], s["cash_available"]), (4, "cash", 5000))
        s = size.size_trade(plan(), cfg(max_loss_per_trade_inr=1000), today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"]), (61, "position cap"))

    def test_mis_leverage_widens_the_cash_limit_only(self):
        s = size.size_trade(plan(), cfg(max_loss_per_trade_inr=5000, max_position_pct=500, max_order_inr=500000),
                            today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"]), (73, "cash"))            # Rs 90,000 / 1227.80, cash only
        s5 = size.size_trade(plan(), cfg(max_loss_per_trade_inr=5000, max_position_pct=500, max_order_inr=500000,
                                         mis_leverage=5), today=TODAY)
        self.assertEqual((s5["qty"], s5["bound_by"]), (366, "cash"))         # Rs 4,50,000 / 1227.80
        self.assertEqual(s5["buying_power"], 450000)
        self.assertEqual(s5["margin_required"], round(s5["cost"] / 5, 2))
        self.assertLessEqual(s5["margin_required"], 90000)
        self.assertIn("5x MIS leverage", s5["limits"][-1]["how"])
        # the default is conservative: cash only
        self.assertEqual(size.DEFAULTS["mis_leverage"], 1)
        # leverage never raises the max-loss limit: the stop still decides
        s = size.size_trade(plan(), cfg(mis_leverage=5), today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"]), (40, "max loss"))
        self.assertIn("Margin blocked", size.plan_report(s, size.bracket_order(s)))
        with self.assertRaises(size.SizeError):
            size.size_trade(plan(), cfg(mis_leverage=0.5), today=TODAY)

    def test_a_fresh_higher_price_means_a_bigger_risk(self):
        s = size.size_trade(plan(), cfg(min_reward_risk=0, min_net_reward_risk=0), price=1229.40, today=TODAY)
        self.assertEqual((s["entry"], s["entry_from"], s["risk_per_share"]), (1229.4, "price", 14.05))
        self.assertEqual((s["qty"], s["max_loss"], s["reward_risk"]), (35, 491.75, 0.77))
        self.assertIsNone(s["refusal"])
        s = size.size_trade(plan(), cfg(), price=1229.40, today=TODAY)
        self.assertIn("reward:risk 0.77 (target 1240.25, entry 1229.40, stop 1215.35) is under your minimum 1",
                      s["refusal"])
        self.assertIsNone(size.bracket_order(s))
        lower = size.size_trade(plan(), cfg(), price=1225.00, today=TODAY)
        self.assertEqual((lower["entry"], lower["qty"]), (1227.8, 40))

    def test_net_reward_risk_can_refuse_a_plan_gross_reward_risk_allows(self):
        s = size.size_trade(plan(), cfg(min_net_reward_risk=0.9), today=TODAY)
        self.assertEqual(s["reward_risk"], 1.0)
        self.assertIn("after costs the reward:risk is 0.81", s["refusal"])
        self.assertIn("under your minimum 0.9", s["refusal"])
        self.assertIsNone(size.bracket_order(s))
        self.assertIsNone(size.size_trade(plan(), cfg(min_net_reward_risk=0.8), today=TODAY)["refusal"])

    def test_prices_file_is_used_only_when_fresh(self):
        with tempfile.TemporaryDirectory() as d:
            pp = os.path.join(d, "prices.json")
            with open(pp, "w") as fh:
                json.dump(prices_doc(1229.40), fh)          # quote time 09:55:13 IST
            base = ["--plan", PLAN, "--config", CFG, "--portfolio", os.path.join(d, "none"), "--prices", pp, "--json"]
            code, text, _ = run(base + ["--now", "2026-10-19 10:00"])
            out = json.loads(text)
            self.assertEqual((code, out["sizing"]["qty"], out["orders"]), (1, 35, []))
            self.assertIn("above the plan's entry", out["notes"][0])
            self.assertIn("09:55 IST", out["notes"][0])
            out = json.loads(run(base + ["--now", "2026-10-19 10:30"])[1])
            self.assertEqual(out["sizing"]["qty"], 40)
            self.assertIn("not used", out["notes"][0])

    def test_the_portfolio_cash_caps_the_size(self):
        with tempfile.TemporaryDirectory() as d:
            pf = os.path.join(d, "portfolio.json")
            with open(pf, "w") as fh:
                json.dump({"cash": 15000, "positions": []}, fh)
            out = json.loads(run(["--plan", PLAN, "--config", CFG, "--portfolio", pf, "--now", NOW, "--json"])[1])
            self.assertEqual((out["sizing"]["qty"], out["sizing"]["bound_by"]), (4, "cash"))

    def test_a_short_sale_is_off_until_allowed(self):
        short = plan(side="sell", entry=1227.80, stop=1240.25, target=1215.35)
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(short, cfg(), today=TODAY)
        self.assertIn("Short selling is off", str(e.exception))
        s = size.size_trade(short, cfg(allow_short=True), today=TODAY)
        self.assertEqual((s["qty"], s["risk_per_share"], s["side"]), (40, 12.45, "sell"))
        o = size.bracket_order(s)
        self.assertEqual((o["transaction_type"], o["exit_transaction_type"], o["product"]), ("SELL", "BUY", "MIS"))
        self.assertEqual((o["stop_loss_trigger_price"], o["target_price"]), (1240.25, 1215.35))
        # a short pays STT on the entry (the sell), not on the cover
        self.assertEqual(s["costs_at_target"]["stt"], round(40 * 1227.8 * 0.00025, 2))
        with self.assertRaises(size.SizeError):
            size.size_trade(plan(side="sell"), cfg(allow_short=True), today=TODAY)   # stop below a short's entry

    def test_bad_plans(self):
        for p, word in ((plan(stop=1230.0), "not below the entry"),
                        (plan(target=1220.0), "already happened"),
                        (plan(target=None), "positive target"),
                        (plan(side="hold"), "buy or sell"),
                        (plan(exchange="NYSE"), "NSE or BSE"),
                        (plan(symbol=""), "no symbol")):
            with self.assertRaises(size.SizeError) as e:
                size.size_trade(p, cfg(), today=TODAY)
            self.assertIn(word, str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(), price=1250.0, today=TODAY)
        self.assertIn("already happened", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(blocked=["reliance"]), today=TODAY)
        self.assertIn("blocked list", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(), today="2026-10-20")
        self.assertIn("make a new plan", str(e.exception))
        self.assertIn("IST", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(product="CNC"), today=TODAY)
        self.assertIn("intraday only", str(e.exception))
        with self.assertRaises(size.SizeError):
            size.size_trade(plan(), cfg(budget=0), today=TODAY)

    def test_symbols_with_ampersand_hyphen_and_suffix(self):
        for sym, want in (("M&M", "M&M"), ("BAJAJ-AUTO", "BAJAJ-AUTO"), ("reliance.ns", "RELIANCE")):
            s = size.size_trade(plan(symbol=sym), cfg(), today=TODAY)
            self.assertEqual(s["symbol"], want)
            self.assertEqual(size.bracket_order(s)["tradingsymbol"], want)
        self.assertEqual(size.size_trade(plan(exchange="BSE"), cfg(), today=TODAY)["exchange"], "BSE")

    def test_under_the_minimum_order(self):
        cheap = plan(symbol="PENNY", entry=4.0, stop=3.0, target=5.0)
        s = size.size_trade(cheap, cfg(max_loss_per_trade_inr=1), today=TODAY)
        self.assertEqual(s["qty"], 1)
        self.assertIn("under your Rs 500 minimum order", s["refusal"])
        self.assertIsNone(size.bracket_order(s))

    def test_missing_plan_and_weights_only_flags(self):
        code, _, err = run(["--plan", "/nonexistent/plan.json", "--config", CFG, "--now", NOW])
        self.assertEqual(code, 1)
        self.assertIn("no plan", err)
        code, _, err = run(["--plan", PLAN, "--config", CFG, "--now", NOW, "--top", "2"])
        self.assertEqual(code, 1)
        self.assertIn("--weights", err)
        code, _, err = run(["--plan", PLAN, "--config", CFG, "--now", "tomorrow"])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)

    def test_indian_digit_grouping(self):
        self.assertEqual(size.money(1234567.5), "Rs 12,34,567.50")
        self.assertEqual(size.money(100000), "Rs 1,00,000")
        self.assertEqual(size.money(500), "Rs 500")
        self.assertEqual(size.money(2913.44), "Rs 2,913.44")
        self.assertEqual(size.money(99999.99), "Rs 99,999.99")
        self.assertEqual(size.group_inr(10000000, 0), "1,00,00,000")


class WeightsMode(unittest.TestCase):
    """The v1 split, kept behind --weights / --targets: Rs 1,00,000, 10% cash, 25% cap, whole shares."""

    def test_the_split(self):
        r = size.size(rows(TARGETS), v1(), prices=PRICES)
        self.assertEqual(r["cash_buffer"], 10000)
        self.assertEqual(r["cap"], 25000)
        self.assertEqual({p["ticker"]: p["shares"] for p in r["positions"]},
                         {"RELIANCE": 20, "HDFCBANK": 31, "TCS": 7, "ITC": 55, "SBIN": 12})
        self.assertEqual(r["invested"], 89764.45)
        self.assertEqual(r["idle"], 235.55)
        self.assertEqual([p["ticker"] for p in r["positions"] if p["capped"]], ["RELIANCE"])
        for p in r["positions"]:
            self.assertAlmostEqual(p["inr"], p["shares"] * PRICES[p["ticker"]], places=2)
            self.assertLessEqual(p["inr"], 25000)
        self.assertAlmostEqual(r["invested"] + r["idle"], 90000, places=2)

    def test_from_inline_weights_and_the_prices_fixture(self):
        w = size.parse_weights(size.weights_from_arg("RELIANCE=30.67,HDFCBANK=23.85,TCS=17.56,ITC=15.11,SBIN=12.80"))
        with open(PRICES_FILE) as fh:
            prices = size.load_prices(PRICES_FILE)
        self.assertEqual(prices, PRICES)
        r = size.size(w, v1(), prices=prices)
        self.assertEqual(r["invested"], 89764.45)

    def test_symbols_with_special_characters_in_inline_weights(self):
        self.assertEqual(size.weights_from_arg("M&M=5,BAJAJ-AUTO=7"), {"M&M": "5", "BAJAJ-AUTO": "7"})

    def test_renormalised_weights(self):
        r = size.size(rows(TARGETS), v1(), prices=PRICES)
        shown = {p["ticker"]: round(p["weight"], 1) for p in r["positions"]}
        self.assertEqual(shown, {"RELIANCE": 30.7, "HDFCBANK": 23.9, "TCS": 17.6, "ITC": 15.1, "SBIN": 12.8})

    def test_orders_are_kite_shaped(self):
        r = size.size(rows(TARGETS), v1(), prices=PRICES)
        orders = size.orders_from(r, v1(), "illustrative weights")
        self.assertEqual({k: v for k, v in orders[0].items() if k != "why"},
                         {"exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "BUY", "quantity": 20,
                          "product": "MIS", "order_type": "MARKET", "validity": "DAY", "variety": "regular",
                          "tag": "traderin"})
        self.assertIn("capped at 25%", orders[0]["why"])
        for o in orders:
            self.assertIsInstance(o["quantity"], int)
            self.assertNotIn("notional", o)
        self.assertEqual([o["quantity"] for o in orders], [20, 31, 7, 55, 12])

    def test_cap_redistributes_until_nobody_is_over(self):
        w = size.parse_weights({"A": 60, "B": 30, "C": 10})
        r = size.size(w, {"budget": 1000, "cash_buffer_pct": 0, "max_position_pct": 40, "min_order_inr": 1},
                      prices={"A": 1, "B": 1, "C": 1})
        self.assertEqual(inr(r), {"A": 400, "B": 400, "C": 200})
        self.assertEqual(sorted(p["ticker"] for p in r["positions"] if p["capped"]), ["A", "B"])

    def test_everything_capped_leaves_money_idle(self):
        w = size.parse_weights({"RELIANCE": 50, "ITC": 50})
        r = size.size(w, v1(), prices=PRICES)
        self.assertEqual(r["idle"], 90000 - r["invested"])
        self.assertGreater(r["idle"], 39000)
        self.assertIn("every stock is at its cap", size.report(r, size.orders_from(r)))

    def test_slices_under_the_minimum_are_dropped_and_shared_out(self):
        w = size.parse_weights({"A": 90, "B": 7, "C": 3})
        r = size.size(w, {"budget": 10000, "cash_buffer_pct": 10, "max_position_pct": 100, "min_order_inr": 500},
                      prices={"A": 10, "B": 10, "C": 10})
        self.assertNotIn("C", inr(r))
        self.assertTrue(all(v >= 500 for v in inr(r).values()))
        self.assertEqual(r["dropped"][0]["ticker"], "C")

    def test_blocked_symbols_are_dropped_first(self):
        r = size.size(rows(TARGETS), v1(blocked=["itc"]), prices=PRICES)
        self.assertNotIn("ITC", inr(r))
        self.assertIn("blocked", r["dropped"][0]["reason"])

    def test_top_n(self):
        r = size.size(rows(TARGETS), v1(max_position_pct=100), prices=PRICES, top=2)
        self.assertEqual(sorted(inr(r)), ["HDFCBANK", "RELIANCE"])

    def test_whole_shares_always_need_prices(self):
        with self.assertRaises(size.SizeError) as e:
            size.size(rows(TARGETS), v1())
        self.assertIn("whole shares need a price", str(e.exception))
        with self.assertRaises(size.SizeError):
            size.size(rows(TARGETS), v1(), prices={"RELIANCE": 1209.0})

    def test_no_budget_and_duplicates_are_errors(self):
        with self.assertRaises(size.SizeError):
            size.size(rows(TARGETS), {"cash_buffer_pct": 10}, prices=PRICES)
        with self.assertRaises(size.SizeError):
            size.size([{"ticker": "ITC", "name": "", "weight": 1}, {"ticker": "ITC", "name": "", "weight": 2}],
                      v1(), prices=PRICES)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            c = os.path.join(d, "config.json")
            with open(c, "w") as fh:
                json.dump(v1(), fh)
            out = os.path.join(d, "trader-in", "orders.json")
            code, text, _ = run(["--targets", TARGETS, "--config", c, "--prices", PRICES_FILE, "--write", out])
            self.assertEqual(code, 0)
            self.assertIn("left idle", text)
            self.assertIn("require_stop", text)
            self.assertIn("Rs 89,764.45", text)
            with open(out) as fh:
                doc = json.load(fh)
            self.assertEqual([o["tradingsymbol"] for o in doc["orders"]],
                             ["RELIANCE", "HDFCBANK", "TCS", "ITC", "SBIN"])
            code, text, _ = run(["--targets", TARGETS, "--config", c, "--prices", PRICES_FILE, "--json"])
            self.assertEqual(json.loads(text)["result"]["invested"], 89764.45)
            code, _, err = run(["--targets", "/nonexistent/targets.json", "--config", c])
            self.assertEqual(code, 1)
            self.assertIn("no weights file", err)
            code, _, err = run(["--targets", TARGETS, "--config", c, "--prices", os.path.join(d, "none.json")])
            self.assertEqual(code, 1)
            self.assertIn("no prices", err)


if __name__ == "__main__":
    unittest.main()
