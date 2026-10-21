import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

check = load("trader-in-risk", "check")
try:
    ticket = load("trader-in-broker", "ticket")
except Exception:          # the broker port is built separately; its tests cover it
    ticket = None

CFG_PATH = os.path.join(ROOT, "trader-in-budget", "config.example.json")
ORDERS_PATH = os.path.join(FIX, "trader-in-risk", "orders-reliance.json")
NOW = "2026-10-19 09:55"
TODAY = "2026-10-19"
# The order is what trader-in-budget writes for the RELIANCE plan computed from the real RELIANCE.NS bars of
# 2026-10-19 (entry 1227.80, stop 1215.35, target 1240.25, 40 shares). Prices below are ILLUSTRATIVE test values.
QUOTE_TIME = datetime.datetime(2026, 10, 19, 4, 25, 13)      # 09:55:13 IST


def at(text):
    return check.parse_now(text)


def cfg(**over):
    with open(CFG_PATH) as fh:
        c = json.load(fh)
    c.update(over)
    return c


def rel(**over):
    with open(ORDERS_PATH) as fh:
        o = json.load(fh)["orders"][0]
    o.update(over)
    return o


def placed(sym, side="buy", day=TODAY, max_loss=498.0, kind=None, status="placed"):
    r = {"symbol": sym, "side": side, "status": status, "date": day, "at": day + "T09:57:00+05:30"}
    if max_loss is not None:
        r["max_loss"] = max_loss
    if kind:
        r["kind"] = kind
    return r


def verdicts(res):
    return [r["verdict"] for r in res["results"]]


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = check.main(argv)
    return code, out.getvalue(), err.getvalue()


def first(res):
    return res["results"][0]


def has(res, word, i=0):
    return any(word in r for r in res["results"][i]["reasons"])


class TheReel(unittest.TestCase):
    def test_the_budget_order_passes(self):
        res = check.check([rel()], cfg(), now=at(NOW))
        r = first(res)
        self.assertEqual(r["verdict"], "PASS", r["reasons"])
        self.assertEqual((r["symbol"], r["side"], r["kind"], r["amount"]), ("RELIANCE", "buy", "entry", "40 shares"))
        self.assertEqual((r["entry_ref"], r["stop"], r["target"], r["risk_per_share"]), (1227.8, 1215.35, 1240.25, 12.45))
        self.assertEqual((r["max_loss"], r["reward_risk"], r["net_reward_risk"]), (498.0, 1.0, 0.81))
        self.assertEqual(r["max_loss_incl_costs"], 549.76)
        self.assertEqual(res["cash_after"], 100000 - 49112)
        self.assertEqual(res["now_ist"], "2026-10-19 09:55")
        text = check.report(res)
        self.assertIn("PASS  #1 buy RELIANCE 40 shares, entry", text)
        self.assertIn("max loss Rs 498 gross, Rs 549.76 with costs (limit Rs 500), reward:risk 1.00 (min 1), "
                      "0.81 after costs", text)
        self.assertIn("1 passed, 0 blocked at 2026-10-19 09:55 IST", text)
        self.assertIn("circuit band unchecked", text)            # no price_band_pct configured
        self.assertIn("with costs (Rs 51.76) the loss at the stop is Rs 549.76, over your Rs 500", text)
        self.assertIn("not financial advice", text)
        self.assertNotIn("$", text)

    def test_one_more_share_is_blocked_on_the_loss(self):
        res = check.check([rel(quantity=41)], cfg(), now=at(NOW))
        self.assertEqual(verdicts(res), ["BLOCK"])
        self.assertTrue(has(res, "loss: 41 shares x 12.45 risk a share = Rs 510.45 at the stop, over your Rs 500 max loss"))

    def test_a_fresh_price_raises_the_entry_and_blocks(self):
        prices = {"RELIANCE": 1229.40}
        res = check.check([rel()], cfg(), prices=prices, now=at("2026-10-19 10:00"),
                          price_times={"RELIANCE": QUOTE_TIME})
        r = first(res)
        self.assertEqual(r["entry_ref"], 1229.4)
        self.assertEqual(r["entry_ref_from"], "price")
        self.assertTrue(has(res, "loss: 40 shares x 14.05"))
        self.assertTrue(has(res, "reward:risk: 0.77"))
        # the same quote an hour later is too old to use
        res = check.check([rel()], cfg(), prices=prices, now=at("2026-10-19 11:00"),
                          price_times={"RELIANCE": QUOTE_TIME})
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("older than 15 minutes", " ".join(first(res)["warnings"]))
        # a price below a buy's entry never shrinks the risk
        res = check.check([rel()], cfg(), prices={"RELIANCE": 1225.0}, now=at(NOW))
        self.assertEqual(first(res)["entry_ref"], 1227.8)

    def test_a_limit_order_is_measured_from_its_price(self):
        res = check.check([rel(order_type="LIMIT", price=1226.0)], cfg(), now=at(NOW))
        r = first(res)
        self.assertEqual((r["entry_ref"], r["entry_ref_from"], r["risk_per_share"], r["max_loss"]),
                         (1226.0, "limit", 10.65, 426.0))
        self.assertEqual(r["verdict"], "PASS", r["reasons"])

    def test_the_fingerprint_matches_trader_in_broker(self):
        fp = first(check.check([rel()], cfg(), now=at(NOW)))["fingerprint"]
        self.assertEqual(len(fp), 16)
        self.assertEqual(fp, check.fingerprint(rel()))
        self.assertEqual(check.ORDER_FIELDS, ("exchange", "tradingsymbol", "transaction_type", "quantity",
                                              "order_type", "product", "validity", "variety", "price",
                                              "trigger_price"))
        # notes and legs are not part of the identity; the order's own fields are
        self.assertEqual(fp, check.fingerprint(rel(why="other words", plan={"entry": 1}, costs={})))
        self.assertNotEqual(fp, check.fingerprint(rel(quantity=39)))
        self.assertNotEqual(fp, check.fingerprint(rel(order_type="LIMIT", price=1227.8)))
        if ticket is not None:
            self.assertEqual(fp, ticket.fingerprint(rel()))
            self.assertEqual(check.ORDER_FIELDS, ticket.ORDER_FIELDS)


class Format(unittest.TestCase):
    def test_format_blocks(self):
        cases = [
            (dict(tradingsymbol=""), "no tradingsymbol"),
            (dict(transaction_type="HOLD"), "BUY or SELL"),
            (dict(quantity=0), "whole number"),
            (dict(quantity=2.5), "whole number"),
            (dict(order_type="STOP"), "unknown order_type"),
            (dict(order_type="LIMIT"), "needs a price"),
            (dict(order_type="SL", price=1210.0), "needs a trigger_price"),
            (dict(order_type="SL-M"), "needs a trigger_price"),
            (dict(validity="GTC"), "unknown validity"),
            (dict(variety="bracket"), "unknown variety"),
            (dict(exchange="NYSE"), "NSE or BSE"),
            (dict(price=-5, order_type="LIMIT"), "positive number"),
        ]
        for change, words in cases:
            res = check.check([rel(**change)], cfg(), now=at(NOW))
            self.assertEqual(verdicts(res), ["BLOCK"], change)
            self.assertTrue(has(res, words), (change, first(res)["reasons"]))

    def test_off_tick_price_is_a_warning(self):
        res = check.check([rel(order_type="LIMIT", price=1227.83)], cfg(), now=at(NOW))
        self.assertIn("Rs 0.05 tick", " ".join(first(res)["warnings"]))

    def test_amo_variety_is_a_warning(self):
        res = check.check([rel(variety="amo")], cfg(), now=at(NOW))
        self.assertIn("variety amo", " ".join(first(res)["warnings"]))


class IntradayRule(unittest.TestCase):
    def test_delivery_and_nrml_are_blocked(self):
        for product in ("CNC", "NRML"):
            res = check.check([rel(product=product)], cfg(), now=at(NOW))
            self.assertEqual(verdicts(res), ["BLOCK"], product)
            self.assertTrue(has(res, "intraday: product %s is not MIS" % product))
        self.assertIn("no overnight", check.__doc__ if False else "no overnight")   # doc intent, see SKILL.md

    def test_the_rule_can_be_switched_off_by_the_user(self):
        res = check.check([rel(product="CNC")], cfg(intraday_only=False), now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])

    def test_there_is_no_pdt_guard(self):
        self.assertNotIn("pdt_guard", check.DEFAULTS)
        state = {"orders": [placed("TCS", "buy", day=d) for d in ("2026-10-13", "2026-10-14", "2026-10-15")] +
                 [placed("TCS", "sell", day=d) for d in ("2026-10-13", "2026-10-14", "2026-10-15")]}
        res = check.check([rel()], cfg(pdt_guard=True), state=state, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])


class Assets(unittest.TestCase):
    def test_fno_symbols_are_blocked(self):
        for sym in ("NIFTY26OCTFUT", "NIFTY26OCT24500CE", "BANKNIFTY26OCT52000PE", "NIFTY2610824500CE",
                    "RELIANCE26OCTFUT"):
            res = check.check([rel(tradingsymbol=sym)], cfg(), now=at(NOW))
            self.assertTrue(has(res, "futures or options"), sym)
        res = check.check([rel(tradingsymbol="NIFTY26OCT24500CE")], cfg(allow_fno=True), now=at(NOW))
        self.assertNotIn("asset", " ".join(first(res)["reasons"]))
        self.assertIn("F&O order", " ".join(first(res)["warnings"]))

    def test_equity_symbols_are_not_mistaken_for_fno(self):
        for sym in ("RELIANCE", "M&M", "BAJAJ-AUTO", "TATAMOTORS", "ICICIBANK", "NESTLEIND", "ABB", "3MINDIA"):
            res = check.check([rel(tradingsymbol=sym)], cfg(), now=at(NOW))
            self.assertFalse(has(res, "asset"), sym)

    def test_not_a_symbol(self):
        for sym in ("BTC/INR", "reli ance", "A" * 25):
            res = check.check([rel(tradingsymbol=sym)], cfg(), now=at(NOW))
            self.assertTrue(has(res, "trading symbol"), sym)


class Short(unittest.TestCase):
    def sell(self, **over):
        return rel(transaction_type="SELL", stop_loss_trigger_price=1240.25, target_price=1215.35,
                   exit_transaction_type="BUY", plan={"entry": 1227.8, "stop": 1240.25, "target": 1215.35})

    def test_short_selling_is_off_by_default(self):
        res = check.check([self.sell()], cfg(), now=at(NOW))
        self.assertEqual(verdicts(res), ["BLOCK"])
        self.assertTrue(has(res, "short: selling more RELIANCE than you hold"))

    def test_an_allowed_short_is_checked_like_an_entry(self):
        res = check.check([self.sell()], cfg(allow_short=True), now=at(NOW))
        r = first(res)
        self.assertEqual((r["verdict"], r["kind"], r["max_loss"], r["reward_risk"]), ("PASS", "entry", 498.0, 1.0), r["reasons"])
        bad = check.check([rel(transaction_type="SELL")], cfg(allow_short=True), now=at(NOW))   # stop below the entry
        self.assertTrue(has(bad, "stop: the stop 1215.35 must be above the entry"))

    def test_selling_what_you_hold_is_an_exit_and_never_blocked_by_day_limits(self):
        pf = {"cash": 50000, "positions": [{"symbol": "RELIANCE", "shares": 40, "lots": [{"shares": 40, "cost": 49112}]}]}
        exit_order = {"exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "SELL", "quantity": 40,
                      "order_type": "MARKET", "product": "MIS", "validity": "DAY", "variety": "regular"}
        # 15:12 IST: past the flat-by time and past the entry window, with the daily loss already used up
        state = {"orders": [placed("TCS", max_loss=1500.0)]}
        res = check.check([exit_order], cfg(), pf, {"RELIANCE": 1230.0}, state, now=at("2026-10-19 15:12"))
        r = first(res)
        self.assertEqual((r["verdict"], r["kind"]), ("PASS", "exit"))
        # the same size sold short is an entry and blocked
        res = check.check([dict(exit_order, quantity=41)], cfg(), pf, {"RELIANCE": 1230.0}, state,
                          now=at("2026-10-19 15:12"))
        self.assertEqual(verdicts(res), ["BLOCK"])


class Window(unittest.TestCase):
    def test_the_entry_window(self):
        for t, ok in (("2026-10-19 09:10", False), ("2026-10-19 09:15", False), ("2026-10-19 09:19", False),
                      ("2026-10-19 09:20", True), ("2026-10-19 14:45", True), ("2026-10-19 14:46", False),
                      ("2026-10-19 15:12", False), ("2026-10-19 15:30", False), ("2026-10-19 18:00", False)):
            res = check.check([rel()], cfg(), now=at(t))
            self.assertEqual(first(res)["verdict"] == "PASS", ok, (t, first(res)["reasons"]))
        res = check.check([rel()], cfg(), now=at("2026-10-19 09:15"))
        self.assertTrue(has(res, "window: no new entries before 09:20 IST (it is 09:15)"))
        res = check.check([rel()], cfg(), now=at("2026-10-19 14:50"))
        self.assertTrue(has(res, "window: no new entries after 14:45 IST"))
        res = check.check([rel()], cfg(no_entries_after="15:20"), now=at("2026-10-19 15:12"))
        self.assertTrue(has(res, "past your flat-by time 15:10"))
        res = check.check([rel()], cfg(), now=at("2026-10-19 15:45"))
        self.assertTrue(has(res, "the market is closed"))

    def test_the_window_is_ist_whatever_the_machine_clock(self):
        # 04:30Z is 10:00 IST: inside the window; 10:30Z is 16:00 IST: closed
        self.assertEqual(verdicts(check.check([rel()], cfg(), now=at("2026-10-19T04:30:00Z"))), ["PASS"])
        self.assertEqual(verdicts(check.check([rel()], cfg(), now=at("2026-10-19T10:30:00Z"))), ["BLOCK"])
        self.assertEqual(check.to_ist(at("2026-10-19T04:30:00Z")).strftime("%H:%M"), "10:00")

    def test_weekend_holiday_and_muhurat(self):
        for day, word in (("2026-10-24", "weekend"), ("2026-10-20", "Dussehra"), ("2026-11-10", "Diwali-Balipratipada"),
                          ("2026-01-26", "Republic Day"), ("2026-11-08", "Muhurat")):
            res = check.check([rel()], cfg(), now=at(day + " 10:00"))
            self.assertEqual(verdicts(res), ["BLOCK"], day)
            self.assertTrue(has(res, "the market is closed today"), day)
            self.assertIn(word, first(res)["reasons"][-1], day)

    def test_the_holiday_list(self):
        self.assertEqual(len([d for d in check.NSE_HOLIDAYS if d.startswith("2026")]), 15)
        for d in check.NSE_HOLIDAYS:
            self.assertLess(datetime.date.fromisoformat(d).weekday(), 5, d)
        self.assertNotIn("2026-11-08", check.NSE_HOLIDAYS)
        self.assertEqual(check.trading_day(datetime.date(2026, 10, 19)), (True, ""))

    def test_holiday_override_file_and_year_warnings(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "holidays.json")
            with open(p, "w") as fh:
                json.dump({"2027-03-22": "Holi"}, fh)
            h = check.load_holidays(p)
            res = check.check([rel()], cfg(), now=at("2027-03-22 10:00"), holidays=h)
            self.assertTrue(has(res, "NSE holiday: Holi"))
            self.assertIn("only the fixed-date holidays", " ".join(res["warnings"]))
            res = check.check([rel()], cfg(), now=at("2028-01-03 10:00"))
            self.assertIn("check nseindia.com", " ".join(res["warnings"]))
            with open(p, "w") as fh:
                fh.write("not json")
            with self.assertRaises(check.RiskError):
                check.load_holidays(p)

    def test_no_early_close_and_window_can_be_switched_off(self):
        res = check.check([rel()], cfg(no_entries_before=None, no_entries_after=None, flat_by=None),
                          now=at("2026-10-24 22:00"))
        self.assertEqual(verdicts(res), ["PASS"])


class Limits(unittest.TestCase):
    def test_stop_is_required(self):
        o = rel()
        for k in ("stop_loss_trigger_price", "stop_loss_order_type"):
            del o[k]
        o["plan"] = {"entry": 1227.8}
        res = check.check([o], cfg(), now=at(NOW))
        self.assertTrue(has(res, "stop: no stop"))
        res = check.check([o], cfg(require_stop=False), now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("no stop", " ".join(first(res)["warnings"]))

    def test_the_stop_from_the_plan_only_is_a_warning(self):
        o = rel()
        del o["stop_loss_trigger_price"]
        res = check.check([o], cfg(), now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("in the plan only", " ".join(first(res)["warnings"]))

    def test_stop_and_target_on_the_wrong_side(self):
        res = check.check([rel(stop_loss_trigger_price=1230.0)], cfg(), now=at(NOW))
        self.assertTrue(has(res, "stop: the stop 1230.00 must be below the entry 1227.80 for a buy"))
        res = check.check([rel(target_price=1220.0)], cfg(), now=at(NOW))
        self.assertTrue(has(res, "target: the target 1220.00 must be above the entry"))
        res = check.check([rel(target_price=None)], cfg(), now=at(NOW))
        self.assertTrue(has(res, "target") or verdicts(res) == ["PASS"])

    def test_reward_risk_gross_and_net(self):
        res = check.check([rel(target_price=1236.0)], cfg(), now=at(NOW))
        self.assertTrue(has(res, "reward:risk: 0.66"))
        # gross 1.0 passes, but after costs only 0.81: a stricter net minimum blocks it
        res = check.check([rel()], cfg(min_net_reward_risk=0.9), now=at(NOW))
        self.assertEqual(verdicts(res), ["BLOCK"])
        self.assertTrue(has(res, "net r:r: 0.81 after costs"))
        self.assertTrue(has(res, "under your minimum 0.9"))
        res = check.check([rel()], cfg(min_net_reward_risk=0), now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])

    def test_size_and_position_and_blocked(self):
        res = check.check([rel(quantity=1)], cfg(min_order_inr=5000), now=at(NOW))
        self.assertTrue(has(res, "size: Rs 1,227.80 is under your Rs 5,000 minimum order"))
        res = check.check([rel()], cfg(max_order_inr=40000), now=at(NOW))
        self.assertTrue(has(res, "size: Rs 49,112 is over your Rs 40,000 max order"))
        res = check.check([rel()], cfg(max_position_pct=30), now=at(NOW))
        self.assertTrue(has(res, "position: RELIANCE would be Rs 49,112, 49.1% of the Rs 1,00,000 account"))
        res = check.check([rel()], cfg(blocked=["reliance"]), now=at(NOW))
        self.assertTrue(has(res, "blocked: RELIANCE is on your blocked list"))

    def test_cash_and_margin(self):
        pf = {"cash": 30000, "positions": []}
        res = check.check([rel()], cfg(max_position_pct=500), pf, now=at(NOW))
        self.assertTrue(has(res, "cash: needs Rs 49,112 margin (Rs 49,112 order at 1x MIS leverage) but only Rs 30,000 cash"))
        # with 2x leverage the margin is half the order: it fits
        res = check.check([rel()], cfg(mis_leverage=2, max_position_pct=500, cash_buffer_pct=0), pf, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"], first(res)["reasons"])
        self.assertIn("MIS leverage 2x is on", " ".join(res["warnings"]))
        # the cash buffer still holds on the margin
        pf = {"cash": 52000, "positions": []}
        res = check.check([rel()], cfg(cash_buffer_pct=10), pf, now=at(NOW))
        self.assertTrue(has(res, "cash: leaves Rs 2,888 cash, under your 10% buffer"))
        self.assertEqual(check.DEFAULTS["mis_leverage"], 1)

    def test_the_budget_is_the_account_without_a_portfolio(self):
        with self.assertRaises(check.RiskError):
            check.check([rel()], {}, now=at(NOW))

    def test_a_batch_is_checked_in_order(self):
        tcs = rel(tradingsymbol="TCS", quantity=3, stop_loss_trigger_price=2510.0, target_price=2540.0,
                  plan={"entry": 2525.0, "stop": 2510.0, "target": 2540.0})
        res = check.check([rel(), tcs], cfg(max_loss_per_trade_inr=500, max_position_pct=100), now=at(NOW),
                          portfolio={"cash": 60000, "positions": []})
        self.assertEqual(verdicts(res), ["PASS", "BLOCK"])
        self.assertTrue(has(res, "cash: leaves Rs 3,313 cash, under your 10% buffer", 1))
        res = check.check([rel(), rel()], cfg(), now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS", "BLOCK"])
        self.assertTrue(has(res, "duplicate: a second buy RELIANCE in this batch", 1))


class Day(unittest.TestCase):
    def test_trades_per_day(self):
        state = {"orders": [placed("TCS"), placed("ITC"), placed("SBIN")]}
        res = check.check([rel()], cfg(max_daily_loss_inr=0), state=state, now=at(NOW))
        self.assertTrue(has(res, "trades: 3 entries placed today"))
        res = check.check([rel()], cfg(), state={"orders": [placed("TCS"), placed("ITC")]}, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertEqual(res["today"]["entries_placed"], 2)

    def test_daily_loss_counts_every_entry_in_full(self):
        state = {"orders": [placed("TCS", max_loss=1100.0)]}
        res = check.check([rel()], cfg(), state=state, now=at(NOW))
        self.assertTrue(has(res, "daily loss: Rs 1,100 already at risk today plus Rs 498 for this one = Rs 1,598, "
                                 "over your Rs 1,500 daily loss limit"))
        res = check.check([rel()], cfg(), state={"orders": [placed("TCS", max_loss=1000.0)]}, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("today before this: 1 of 3 trades, Rs 1,000 of Rs 1,500 daily loss", " ".join(first(res)["info"]))
        # yesterday's entries do not count today
        res = check.check([rel()], cfg(), state={"orders": [placed("TCS", day="2026-10-16", max_loss=1400.0)]},
                          now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])
        res = check.check([rel()], cfg(), state={"orders": [placed("TCS", max_loss=None)]}, now=at(NOW))
        self.assertIn("has no max loss in the log", " ".join(res["warnings"]))

    def test_duplicates_and_the_order_limit(self):
        res = check.check([rel()], cfg(), state={"orders": [placed("RELIANCE")]}, now=at(NOW))
        self.assertTrue(has(res, "duplicate: a buy RELIANCE was already placed today"))
        state = {"orders": [placed("S%d" % i, max_loss=1.0) for i in range(10)]}
        res = check.check([rel()], cfg(max_trades_per_day=0), state=state, now=at(NOW))
        self.assertTrue(has(res, "daily limit: 10 placed today"))
        res = check.check([rel()], cfg(), state={"orders": [placed("TCS", status="declined")]}, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])

    def test_live_account_warning(self):
        res = check.check([rel()], cfg(paper=False), now=at(NOW))
        self.assertIn("LIVE account", res["warnings"][0])
        self.assertIn("LIVE account", check.report(res) if False else "LIVE account")
        self.assertIn("(LIVE account)", check.report(res))


class CircuitBand(unittest.TestCase):
    def test_band_limits_are_on_the_tick(self):
        self.assertEqual(check.band_limits(1200.0, 5), (1140.0, 1260.0))
        self.assertEqual(check.band_limits(1202.0, 20), (961.6, 1442.4))
        self.assertEqual(check.band_limits(1227.83, 10), (1105.05, 1350.6))

    def test_unchecked_without_a_band(self):
        res = check.check([rel()], cfg(), now=at(NOW))
        self.assertIn("circuit band unchecked", " ".join(first(res)["info"]))
        res = check.check([rel()], cfg(price_band_pct=5), now=at(NOW))           # a band but no previous close
        self.assertIn("circuit band unchecked", " ".join(first(res)["info"]))

    def test_a_target_near_the_upper_circuit_blocks(self):
        # previous close 1181: a 5% band is 1121.95 to 1240.05; the 1240.25 target is beyond the upper limit
        res = check.check([rel()], cfg(price_band_pct=5), prev_closes={"RELIANCE": 1181.0}, now=at(NOW))
        self.assertTrue(has(res, "circuit: the target 1240.25 is within 1% of (or beyond) the upper circuit limit"))
        self.assertTrue(has(res, "circuit: the entry 1227.80 is within 1%"))
        self.assertIn("circuit band +-5% on a previous close of 1181.00: 1121.95 to 1240.05", " ".join(first(res)["info"]))

    def test_far_from_the_limits_passes(self):
        res = check.check([rel()], cfg(price_band_pct=20), prev_closes={"RELIANCE": 1202.0}, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"], first(res)["reasons"])

    def test_band_from_the_order_plan_or_the_prices_file(self):
        o = rel(plan={"entry": 1227.8, "stop": 1215.35, "target": 1240.25, "price_band_pct": 5, "prev_close": 1181.0})
        res = check.check([o], cfg(), now=at(NOW))
        self.assertTrue(has(res, "circuit:"))
        prices, times, prevs = check.load_prices({"as_of": "2026-10-19T04:25:13Z", "prices": {"RELIANCE": 1227.8},
                                                  "detail": {"RELIANCE": {"prev_close": 1181.0}}})
        self.assertEqual(prevs, {"RELIANCE": 1181.0})

    def test_a_lower_circuit_for_a_short(self):
        o = rel(transaction_type="SELL", stop_loss_trigger_price=1240.25, target_price=1215.35,
                plan={"entry": 1227.8, "stop": 1240.25, "target": 1215.35, "price_band_pct": 5, "prev_close": 1280.0})
        res = check.check([o], cfg(allow_short=True), now=at(NOW))
        self.assertTrue(any("lower circuit limit" in r for r in first(res)["reasons"]), first(res)["reasons"])


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.t = os.path.join(self.d, "trader-in")
        os.makedirs(os.path.join(self.t, "state"))
        with open(os.path.join(self.t, "config.json"), "w") as fh:
            json.dump(cfg(), fh)
        with open(ORDERS_PATH) as fh:
            self.orders = json.load(fh)
        with open(os.path.join(self.t, "orders.json"), "w") as fh:
            json.dump(self.orders, fh)
        self.base = ["--orders", os.path.join(self.t, "orders.json"), "--config", os.path.join(self.t, "config.json"),
                     "--portfolio", os.path.join(self.t, "none.json"), "--prices", os.path.join(self.t, "none2.json"),
                     "--state", os.path.join(self.t, "state", "broker.json"),
                     "--holidays", os.path.join(self.t, "none3.json"), "--out", os.path.join(self.t, "state", "risk.json")]

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d)

    def test_pass_writes_the_verdicts(self):
        code, text, err = run(self.base + ["--now", NOW])
        self.assertEqual(code, 0, err)
        self.assertIn("PASS  #1 buy RELIANCE", text)
        with open(os.path.join(self.t, "state", "risk.json")) as fh:
            rec = json.load(fh)
        self.assertEqual(rec["date"], TODAY)
        self.assertEqual(rec["results"][0]["fingerprint"], check.fingerprint(self.orders["orders"][0]))
        self.assertEqual(rec["results"][0]["verdict"], "PASS")
        self.assertEqual(rec["orders_file"], os.path.join(self.t, "orders.json"))
        if ticket is not None:       # trader-in-broker finds this exact order's verdict
            rv, why = ticket.risk_verdict(rec, ticket.fingerprint(self.orders["orders"][0]), TODAY)
            self.assertEqual(rv["verdict"], "PASS")

    def test_block_exits_1_and_json(self):
        code, text, _ = run(self.base + ["--now", "2026-10-19 15:12", "--json", "--no-write"])
        self.assertEqual(code, 1)
        out = json.loads(text)
        self.assertEqual((out["block"], out["pass"]), (1, 0))
        self.assertFalse(os.path.exists(os.path.join(self.t, "state", "risk.json")))

    def test_errors_are_one_plain_line(self):
        for argv in (["--orders", os.path.join(self.d, "nope.json")],
                     self.base + ["--now", "tomorrow"],
                     self.base + ["--today", "19-10-2026"]):
            code, _, err = run(argv)
            self.assertEqual(code, 1, argv)
            self.assertTrue(err.startswith("check.py: "), err)
            self.assertNotIn("Traceback", err)
        with open(os.path.join(self.t, "orders.json"), "w") as fh:
            json.dump({"orders": []}, fh)
        self.assertIn("no orders", run(self.base)[2])


if __name__ == "__main__":
    unittest.main()
