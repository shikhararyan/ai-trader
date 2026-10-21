#!/usr/bin/env python3
"""Position sizing for trader-in-budget (Indian equities, NSE/BSE). Standard library only, no network.

Default mode: sizes ONE intraday (MIS) trade from trader-in/plan.json (written by
trader-in-exit) to your budget and your max loss per trade, then writes one
order with its stop-loss and target legs to trader-in/orders.json, in the
field names of the Zerodha Kite order API (exchange, tradingsymbol,
transaction_type, quantity, product MIS, order_type, validity, tag). It never
places anything: trader-in-risk checks the order and trader-in-broker asks
you yes or no. Kite has no bracket orders any more, so the stop and the
target are written as legs of this one proposal and trader-in-broker turns
them into a separate SL order and a separate LIMIT order.

    python3 size.py                                  # trader-in/plan.json + trader-in/config.json
    python3 size.py --write                          # write trader-in/orders.json
    python3 size.py --limit                          # a limit order at the plan's entry
    python3 size.py --limit 1227.80 --write          # a limit order at 1227.80
    python3 size.py --now "2026-10-21 10:15" --json  # pin the clock (IST)

How many shares. Whole shares only.

    shares = floor of the smallest of
      max loss       max_loss_per_trade_inr / risk per share (entry minus stop)
      position cap   budget x max_position_pct / entry
      max order      max_order_inr / entry
      cash           (budget minus the cash buffer) x mis_leverage / entry
                     (and no more than the cash in trader-in/portfolio.json, if you have one)

mis_leverage defaults to 1: cash only, no borrowed money. Set it to what your
broker gives on that stock only if you understand that a loss can then be
several times the cash you put up. The margin the order blocks is shown.

Prices are rounded to the NSE tick of Rs 0.05: the entry or limit to the
nearest tick, the stop AWAY from the entry (a bigger risk, so fewer shares),
the target toward the entry (a smaller reward). The entry it sizes at: a limit
order's limit price; for a market order the plan's entry, or the price in
trader-in/prices.json if that is fresh (under 15 minutes old) and worse for the
trade (higher for a buy), because a price that ran toward the target since the
plan means a bigger loss at the same stop. Zero shares (the stop is too far
away for your max loss) is a plain refusal: no order is written. So is a
reward:risk under min_reward_risk, or a NET reward:risk (after costs) under
min_net_reward_risk.

Costs (intraday equity, rates as of 2026, every rate in config "costs"; check
your broker's contract note): brokerage min(Rs 20, 0.03 % of turnover) on each
order, STT 0.025 % on the sell side, the exchange transaction charge, the SEBI
turnover fee (Rs 10 a crore), 18 % GST on brokerage + exchange + SEBI fees,
stamp duty 0.003 % on the buy side. The report and orders.json carry the
full breakdown at the target and at the stop. The max-loss limit is on the
GROSS loss at the stop (shares x risk); the loss including costs is shown next
to it.

Weights mode (kept from v1, no longer the headline): split a budget across a
list of stocks by weight, in whole shares (Kite takes no rupee amounts).

    python3 size.py --weights RELIANCE=30.67,HDFCBANK=23.85,TCS=17.56 --prices trader-in/prices.json
    python3 size.py --targets my-weights.json --budget 100000 --write

  1. cash buffer   budget x cash_buffer_pct stays in cash, never invested
  2. weights       renormalised to 100 over the stocks you keep (blocked
                   symbols are dropped first; --top N keeps the N biggest)
  3. cap           no stock gets more than max_position_pct of the budget;
                   anything over the cap is shared out to the others by
                   weight, again and again until nobody is over
  4. min order     a slice under min_order_inr is dropped and its weight
                   shared out, so you never place a Rs 40 order
  5. whole shares  needs prices; one more share at a time for the stock
                   furthest below its slice while cash lasts

Money that cannot be invested is reported as "left idle", never hidden.
Education and tooling, not financial advice.
"""

import argparse
import datetime
import json
import math
import os
import sys

DEFAULT_COSTS = {   # intraday equity, rates as of 2026: check your broker's contract note
    "brokerage_flat": 20.0,        # Rs per executed order (capped at brokerage_pct of turnover)
    "brokerage_pct": 0.03,         # percent of turnover
    "stt_sell_pct": 0.025,         # STT, sell side only (delivery would be 0.1 % both sides)
    "exchange_txn_pct": 0.00297,   # NSE transaction charge, percent of turnover
    "exchange_txn_pct_bse": 0.00375,  # BSE differs; verify with your broker
    "sebi_pct": 0.0001,            # Rs 10 per crore
    "gst_pct": 18.0,               # on brokerage + exchange charge + SEBI fee
    "stamp_buy_pct": 0.003,        # buy side only
}

# the example config's keys: missing keys fall back to these
DEFAULTS = {
    "budget": None,
    "cash_buffer_pct": 10,
    "max_position_pct": 75,
    "max_order_inr": 80000,
    "min_order_inr": 500,
    "max_loss_per_trade_inr": 500,
    "max_daily_loss_inr": 1500,
    "max_trades_per_day": 3,
    "max_orders_per_day": 10,
    "min_reward_risk": 1.0,
    "min_net_reward_risk": 0.8,
    "require_stop": True,
    "no_entries_before": "09:20",
    "no_entries_after": "14:45",
    "flat_by": "15:10",
    "exchange": "NSE",
    "product": "MIS",
    "intraday_only": True,
    "mis_leverage": 1,
    "stop_order_type": "SL-M",
    "sl_limit_buffer_pct": 0.25,
    "price_band_pct": None,
    "broker": "zerodha",
    "paper": True,
    "blocked": [],
    "allow_fno": False,
    "allow_short": False,
}
EPS = 1e-9
TICK = 0.05
FRESH_MINUTES = 15
IST = datetime.timedelta(hours=5, minutes=30)   # fixed offset, India has no daylight saving
SETUP_WORDS = {"orb": "opening-range breakout", "flag": "flag", "bounce": "oversold bounce"}
TAG = "traderin"      # Kite tags are alphanumeric, up to 20 characters


class SizeError(Exception):
    pass


# ---------------------------------------------------------------- time (IST, fixed UTC+5:30)

def to_ist(utc):
    return utc.replace(tzinfo=None) + IST


def ist_to_utc(local):
    return local - IST


def parse_now(text):
    """ISO time -> naive UTC. A time without an offset is taken as IST."""
    if not text:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise SizeError("--now wants a time like \"2026-10-21 10:15\" (IST) or ...Z (UTC)")
    if dt.tzinfo is None:
        return ist_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def parse_utc(text):
    """"2026-10-21T04:52:13Z" -> naive UTC, or None."""
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = (dt - dt.utcoffset()).replace(tzinfo=None)
    return dt


def utc_iso(now_utc=None):
    now_utc = now_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    return now_utc.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- inputs

def read_json(path, what):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise SizeError("no %s at %s" % (what, path))
    except json.JSONDecodeError as e:
        raise SizeError("%s is not valid JSON: %s" % (path, e))


def load_config(path):
    cfg = dict(DEFAULTS)
    if path and os.path.exists(path):
        user = read_json(path, "config")
        if not isinstance(user, dict):
            raise SizeError("%s is not a JSON object" % path)
        cfg.update(user)
    return cfg


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse_weights(data):
    """Accept a weights file, a {symbol: weight} dict or a list of rows.

    Returns [{"ticker", "name", "weight"}] with weight as a float."""
    if isinstance(data, dict) and "weights" in data:
        data = data["weights"]
    rows = []
    if isinstance(data, dict):
        for t, w in data.items():
            rows.append({"ticker": t, "name": "", "weight": w})
    elif isinstance(data, list):
        for i, r in enumerate(data):
            if not isinstance(r, dict):
                raise SizeError("weights[%d] is not an object" % i)
            t = r.get("ticker") or r.get("symbol")
            w = r.get("weight", r.get("weight_pct", r.get("pct")))
            if not t or w is None:
                raise SizeError("weights[%d] needs a symbol and a weight" % i)
            rows.append({"ticker": t, "name": r.get("name", ""), "weight": w})
    else:
        raise SizeError("weights must be a list or an object")
    out = []
    for r in rows:
        try:
            w = float(r["weight"])
        except (TypeError, ValueError):
            raise SizeError("weight for %s is not a number: %r" % (r["ticker"], r["weight"]))
        out.append({"ticker": str(r["ticker"]).strip().upper(), "name": r["name"] or "", "weight": w})
    return out


def weights_from_arg(text):
    """RELIANCE=30.67,TCS=17.56 -> {symbol: weight}"""
    out = {}
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise SizeError("--weights wants SYMBOL=WEIGHT pairs, got %r" % part)
        t, w = part.rsplit("=", 1)      # rsplit: M&M=5 and BAJAJ-AUTO=5 both fine
        out[t.strip().upper()] = w.strip()
    return out


def load_prices(path):
    if not path:
        return {}
    data = read_json(path, "prices")
    prices = data.get("prices", data) if isinstance(data, dict) else {}
    out = {}
    for t, p in prices.items():
        try:
            out[str(t).upper()] = float(p)
        except (TypeError, ValueError):
            continue
    return out


def price_time(doc, sym):
    """When this symbol's price is from: the quote's own time (detail[sym].time), else when it
    was fetched (detail[sym].fetched), else the file's as_of."""
    det = ((doc or {}).get("detail") or {}).get(sym) or {}
    for key in ("time", "fetched"):
        t = parse_utc(det.get(key))
        if t:
            return t
    return parse_utc((doc or {}).get("as_of"))


def fresh_price(doc, sym, now_utc, minutes=FRESH_MINUTES):
    """(price, fetched_utc, fresh) for sym from a prices.json doc, or (None, None, False)."""
    if not isinstance(doc, dict):
        return None, None, False
    p = _f((doc.get("prices") or {}).get(sym))
    if p is None or p <= 0:
        return None, None, False
    t = price_time(doc, sym)
    if t is None:
        return p, None, False
    age = (now_utc - t).total_seconds()
    return p, t, -60 <= age <= minutes * 60


# ---------------------------------------------------------------- money helpers

def tick_round(x, tick=TICK):
    """Nearest NSE tick (Rs 0.05), half up. 1227.82 -> 1227.80, 1227.83 -> 1227.85."""
    return round(math.floor(round(float(x) / tick, 2) + 0.5 + EPS) * tick, 2)


def tick_down(x, tick=TICK):
    return round(math.floor(round(float(x) / tick, 2) + EPS) * tick, 2)


def tick_up(x, tick=TICK):
    return round(math.ceil(round(float(x) / tick, 2) - EPS) * tick, 2)


def shares_for(inr_amount, per_share):
    """Whole shares that fit in inr_amount at per_share, in exact integer paise."""
    u, p = int(round(float(inr_amount) * 100)), int(round(float(per_share) * 100))
    if p <= 0 or u <= 0:
        return 0
    return u // p


def _price(x):
    """1227.8 -> "1227.80"."""
    return "%.2f" % round(float(x), 2)


def _num(x):
    """1250 -> "1250", 1118.13 -> "1118.13"."""
    x = round(float(x), 2)
    if abs(x - round(x)) < 0.005:
        return str(int(round(x)))
    return "%.2f" % x


def group_inr(x, decimals=2):
    """Indian digit grouping: 1234567.5 -> '12,34,567.50'."""
    s = "%.*f" % (decimals, abs(float(x)))
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return ("-" if float(x) < 0 and float(s) != 0 else "") + whole + (("." + frac) if frac else "")


def money(x):
    """Rs 50, Rs 2,913.44, Rs 12,34,567.50 (Indian grouping, no .00 on whole rupees)."""
    x = float(x)
    if abs(x - round(x)) < 0.005:
        return "Rs " + group_inr(round(x), 0)
    return "Rs " + group_inr(x, 2)


# ---------------------------------------------------------------- Indian intraday costs

def trade_costs(buy_price, sell_price, qty, costs=None, exchange="NSE"):
    """Round-trip costs of one intraday (MIS) equity trade, in Rs, itemised.
    Brokerage is min(flat, pct of turnover) on EACH of the two orders; STT on the sell side only;
    exchange charge and SEBI fee on total turnover; GST on brokerage + exchange + SEBI; stamp on the buy side.
    Rates as of 2026 (config "costs"); check your broker's contract note."""
    c = dict(DEFAULT_COSTS)
    c.update(costs or {})
    buy_t, sell_t = buy_price * qty, sell_price * qty
    flat, pct = float(c["brokerage_flat"]), float(c["brokerage_pct"]) / 100.0
    brokerage = min(flat, buy_t * pct) + min(flat, sell_t * pct)
    stt = sell_t * float(c["stt_sell_pct"]) / 100.0
    txn_key = "exchange_txn_pct_bse" if str(exchange).upper() == "BSE" else "exchange_txn_pct"
    exch = (buy_t + sell_t) * float(c[txn_key]) / 100.0
    sebi = (buy_t + sell_t) * float(c["sebi_pct"]) / 100.0
    gst = (brokerage + exch + sebi) * float(c["gst_pct"]) / 100.0
    stamp = buy_t * float(c["stamp_buy_pct"]) / 100.0
    total = brokerage + stt + exch + sebi + gst + stamp
    return {"brokerage": round(brokerage, 2), "stt": round(stt, 2), "exchange": round(exch, 2),
            "sebi": round(sebi, 2), "gst": round(gst, 2), "stamp": round(stamp, 2), "total": round(total, 2)}


# ---------------------------------------------------------------- plan mode (the default)

def size_trade(plan, cfg, budget=None, limit=None, price=None, cash=None, today=None):
    """Pure function: one plan + your rules -> the sizing (a dict). qty may be 0.

    limit  the limit price for a limit order (None = market)
    price  a FRESH latest price; a market order is sized at the worse of it and the plan's entry
    cash   the cash in trader-in/portfolio.json, if there is one
    today  IST date (YYYY-MM-DD); a plan for another day is refused"""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    if not isinstance(plan, dict):
        raise SizeError("the plan is not a JSON object")
    sym = str(plan.get("symbol") or "").strip().upper()
    for suf in (".NS", ".BO"):
        if sym.endswith(suf):
            sym = sym[:-len(suf)]
    if not sym:
        raise SizeError("the plan has no symbol (run trader-in-exit)")
    exchange = str(plan.get("exchange") or c.get("exchange") or "NSE").upper()
    if exchange not in ("NSE", "BSE"):
        raise SizeError("exchange must be NSE or BSE, got %r" % exchange)
    product = str(c.get("product") or "MIS").upper()
    if product != "MIS":
        raise SizeError("this pack trades intraday only: product must be MIS, config says %r. "
                        "Delivery (CNC) is not supported" % product)
    side = str(plan.get("side") or "buy").strip().lower()
    if side not in ("buy", "sell"):
        raise SizeError("the plan's side must be buy or sell, got %r" % side)
    long = side == "buy"
    if not long and not c.get("allow_short"):
        raise SizeError("the plan is a short sale (sell first, MIS). Short selling is off: set "
                        "\"allow_short\": true in trader-in/config.json if you understand the risk "
                        "(losses on a short are not capped by the price falling to zero)")
    if today and plan.get("date") and str(plan["date"]) != today:
        raise SizeError("the plan is for %s and today is %s in IST: make a new plan with trader-in-exit"
                        % (plan["date"], today))
    entry_plan, stop, target = _f(plan.get("entry")), _f(plan.get("stop")), _f(plan.get("target"))
    for name, v in (("entry", entry_plan), ("stop", stop), ("target", target)):
        if v is None or v <= 0:
            raise SizeError("the plan needs a positive %s (run trader-in-exit); an order with a stop and a "
                            "target needs entry, stop and target" % name)
    blocked = {str(b).upper() for b in (c.get("blocked") or [])}
    if sym in blocked:
        raise SizeError("%s is on your blocked list" % sym)

    budget = float(budget if budget is not None else (c.get("budget") or 0))
    if budget <= 0:
        raise SizeError("no budget: pass --budget or set \"budget\" in trader-in/config.json")
    buf_pct = float(c.get("cash_buffer_pct") or 0)
    if not 0 <= buf_pct < 100:
        raise SizeError("cash_buffer_pct must be between 0 and 100")
    lev = _f(c.get("mis_leverage")) or 1.0
    if lev < 1:
        raise SizeError("mis_leverage must be 1 (cash only) or more")

    if limit is not None:
        ref, ref_from = tick_round(limit), "limit"
    elif price is not None and ((tick_round(price) > tick_round(entry_plan)) if long
                                else (tick_round(price) < tick_round(entry_plan))):
        ref, ref_from = tick_round(price), "price"
    else:
        ref, ref_from = tick_round(entry_plan), "plan"
    # the stop rounds AWAY from the entry (a bigger risk), the target TOWARD it (a smaller reward)
    stop = tick_down(stop) if long else tick_up(stop)
    target = tick_down(target) if long else tick_up(target)
    if long and stop >= ref:
        raise SizeError("the stop %s is not below the entry %s; a buy needs its stop underneath"
                        % (_price(stop), _price(ref)))
    if not long and stop <= ref:
        raise SizeError("the stop %s is not above the entry %s; a short sale needs its stop above"
                        % (_price(stop), _price(ref)))
    if (long and target <= ref) or (not long and target >= ref):
        raise SizeError("the target %s is not %s the entry %s: the move has already happened. "
                        "Skip it or make a new plan with trader-in-exit"
                        % (_price(target), "above" if long else "below", _price(ref)))
    risk_c = int(round(abs(ref - stop) * 100))
    reward_c = int(round(abs(target - ref) * 100))
    risk = risk_c / 100.0

    cash_buffer = round(budget * buf_pct / 100.0, 2)
    available = budget - cash_buffer
    cash_note = "budget %s minus the %s cash buffer" % (money(budget), money(cash_buffer))
    if cash is not None and cash - cash_buffer < available - 0.005:
        available = cash - cash_buffer
        cash_note = "cash %s in trader-in/portfolio.json minus the %s buffer" % (money(cash), money(cash_buffer))
    available = max(round(available, 2), 0.0)
    buying_power = round(available * lev, 2)
    if lev > 1:
        cash_note += " x %sx MIS leverage" % _num(lev)

    limits = []
    max_loss = _f(c.get("max_loss_per_trade_inr"))
    if max_loss:
        limits.append({"name": "max loss", "inr": max_loss, "per": risk, "shares": shares_for(max_loss, risk),
                       "how": "%s max loss / %s risk a share" % (money(max_loss), _price(risk))})
    cap_pct = _f(c.get("max_position_pct"))
    if cap_pct:
        cap = round(budget * cap_pct / 100.0, 2)
        limits.append({"name": "position cap", "inr": cap, "per": ref, "shares": shares_for(cap, ref),
                       "how": "%s%% of %s = %s / %s" % (_num(cap_pct), money(budget), money(cap), _price(ref))})
    max_order = _f(c.get("max_order_inr"))
    if max_order:
        limits.append({"name": "max order", "inr": max_order, "per": ref, "shares": shares_for(max_order, ref),
                       "how": "%s / %s" % (money(max_order), _price(ref))})
    limits.append({"name": "cash", "inr": buying_power, "per": ref, "shares": shares_for(buying_power, ref),
                   "how": "%s = %s / %s" % (cash_note, money(buying_power), _price(ref))})

    qty = max(0, min(l["shares"] for l in limits))
    bound = [l["name"] for l in limits if l["shares"] == qty]
    for l in limits:
        l["binds"] = l["name"] == bound[0]
    cost = round(qty * ref, 2)
    loss = round(qty * risk_c / 100.0, 2)
    profit = round(qty * reward_c / 100.0, 2)
    # round-trip costs at the target and at the stop, itemised
    if long:
        costs_t = trade_costs(ref, target, qty, c.get("costs"), exchange)
        costs_s = trade_costs(ref, stop, qty, c.get("costs"), exchange)
    else:
        costs_t = trade_costs(target, ref, qty, c.get("costs"), exchange)
        costs_s = trade_costs(stop, ref, qty, c.get("costs"), exchange)
    loss_costs = round(loss + costs_s["total"], 2)
    profit_net = round(profit - costs_t["total"], 2)
    net_rr = round(profit_net / loss_costs, 2) if qty and loss_costs > 0 else None
    min_rr, min_net = _f(c.get("min_reward_risk")), _f(c.get("min_net_reward_risk"))
    refusal = None
    if qty == 0:
        if bound[0] == "max loss":
            refusal = ("one share risks %s (entry %s %s stop %s), more than your %s max loss per trade. "
                       "No order. Skip this trade, or plan a closer stop with trader-in-exit."
                       % (money(risk), _price(ref), "minus" if long else "to", _price(stop), money(max_loss)))
        else:
            refusal = ("one share of %s costs %s, more than your %s limit (%s). No order."
                       % (sym, money(ref), bound[0], limits[[l["name"] for l in limits].index(bound[0])]["how"]))
    elif min_rr and reward_c < min_rr * risk_c - EPS:
        refusal = ("reward:risk %.2f (target %s, entry %s, stop %s) is under your minimum %s, so trader-in-risk "
                   "would block it. No order. Skip it, or make a new plan with trader-in-exit."
                   % (reward_c / float(risk_c), _price(target), _price(ref), _price(stop), _num(min_rr)))
    elif min_net and net_rr is not None and net_rr < min_net - EPS:
        refusal = ("after costs the reward:risk is %.2f (%s profit at the target after %s of costs, against %s "
                   "loss at the stop with costs), under your minimum %s, so trader-in-risk would block it. "
                   "No order. A wider target or a bigger stop distance makes costs matter less."
                   % (net_rr, money(profit_net), money(costs_t["total"]), money(loss_costs), _num(min_net)))
    elif cost < float(c.get("min_order_inr") or 0) - 0.005:
        refusal = ("%d share%s of %s is %s, under your %s minimum order. No order."
                   % (qty, "" if qty == 1 else "s", sym, money(cost), money(c["min_order_inr"])))
    return {
        "symbol": sym, "exchange": exchange, "product": product, "side": side, "setup": plan.get("setup", ""),
        "date": plan.get("date"), "entry_time": plan.get("entry_time", ""), "entry_plan": tick_round(entry_plan),
        "entry": ref, "entry_from": ref_from, "stop": stop, "target": target,
        "risk_per_share": risk, "reward_risk": round(reward_c / float(risk_c), 2), "net_reward_risk": net_rr,
        "stop_label": plan.get("stop_label", ""), "target_label": plan.get("target_label", ""),
        "budget": budget, "cash_buffer_pct": buf_pct, "cash_buffer": cash_buffer, "cash_available": available,
        "mis_leverage": lev, "buying_power": buying_power,
        "max_loss_per_trade_inr": max_loss, "limits": limits, "qty": qty, "bound_by": bound[0],
        "cost": cost, "margin_required": round(cost / lev, 2), "max_loss": loss, "max_loss_incl_costs": loss_costs,
        "max_profit": profit, "profit_after_costs": profit_net,
        "costs_at_target": costs_t, "costs_at_stop": costs_s,
        "flat_by": plan.get("flat_by") or c.get("flat_by"),
        "order_type": "limit" if limit is not None else "market",
        "stop_order_type": str(c.get("stop_order_type") or "SL-M").upper(),
        "sl_limit_buffer_pct": _f(c.get("sl_limit_buffer_pct")) or 0.0,
        "price_band_pct": _f(c.get("price_band_pct")), "refusal": refusal,
    }


def bracket_order(s):
    """The one proposed order with its stop and target legs, Kite order-API field names.
    Prices are JSON numbers rounded to the Rs 0.05 tick, quantity a whole number. Kite has no bracket
    orders: trader-in-broker places the entry, then a separate SL order and a separate LIMIT order.
    The extra keys (why, plan, costs) are notes for trader-in-risk and trader-in-broker, never sent to Kite."""
    if s["refusal"] or s["qty"] <= 0:
        return None
    long = s["side"] == "buy"
    o = {"exchange": s["exchange"], "tradingsymbol": s["symbol"],
         "transaction_type": "BUY" if long else "SELL", "quantity": int(s["qty"]), "product": s["product"],
         "order_type": "LIMIT" if s["order_type"] == "limit" else "MARKET", "validity": "DAY",
         "variety": "regular", "tag": TAG}
    if s["order_type"] == "limit":
        o["price"] = round(s["entry"], 2)
    o["stop_loss_order_type"] = s["stop_order_type"]
    o["stop_loss_trigger_price"] = round(s["stop"], 2)
    if s["stop_order_type"] == "SL":
        buf = s["sl_limit_buffer_pct"] / 100.0
        o["stop_loss_price"] = tick_down(s["stop"] * (1 - buf)) if long else tick_up(s["stop"] * (1 + buf))
    o["target_price"] = round(s["target"], 2)
    o["exit_transaction_type"] = "SELL" if long else "BUY"
    setup = SETUP_WORDS.get(s["setup"], s["setup"] or "day trade")
    why = ("%s on %s: %d shares, bound by your %s (%d x %s = %s gross at the stop, %s with costs)"
           % (setup, s["symbol"], s["qty"], {"max loss": "%s max loss per trade" % money(s["max_loss_per_trade_inr"] or 0),
                                              "position cap": "position cap", "max order": "max order",
                                              "cash": "cash after the buffer"}[s["bound_by"]],
              s["qty"], _price(s["risk_per_share"]), money(s["max_loss"]), money(s["max_loss_incl_costs"])))
    o.update({
        "why": why,
        "plan": {"entry": s["entry"], "stop": s["stop"], "target": s["target"],
                 "risk_per_share": s["risk_per_share"], "max_loss": s["max_loss"],
                 "max_loss_incl_costs": s["max_loss_incl_costs"], "reward_risk": s["reward_risk"],
                 "net_reward_risk": s["net_reward_risk"], "setup": s["setup"], "entry_time": s["entry_time"],
                 "flat_by": s["flat_by"], "price_band_pct": s["price_band_pct"],
                 "mis_leverage": s["mis_leverage"], "margin_required": s["margin_required"]},
        "costs": {"currency": "INR", "note": "intraday equity, rates as of 2026, check your broker's contract note",
                  "at_target": s["costs_at_target"], "at_stop": s["costs_at_stop"],
                  "profit_after_costs_at_target": s["profit_after_costs"],
                  "loss_incl_costs_at_stop": s["max_loss_incl_costs"]},
    })
    return o


COST_ROWS = (("brokerage", "brokerage"), ("stt", "STT (sell side)"), ("exchange", "exchange charge"),
             ("sebi", "SEBI fee"), ("gst", "GST on fees"), ("stamp", "stamp duty (buy)"), ("total", "total"))


def plan_report(s, order, notes=()):
    lines = []
    setup = SETUP_WORDS.get(s["setup"], s["setup"] or "setup")
    long = s["side"] == "buy"
    lines.append("%s %s (%s %s), %s, entry %s%s" % (s["symbol"], s["side"], s["exchange"], s["product"], setup,
                                                    _price(s["entry_plan"]),
                                                    (" at " + s["entry_time"]) if s["entry_time"] else ""))
    lines.append("Stop %s%s. Target %s%s." % (_price(s["stop"]), (": " + s["stop_label"]) if s["stop_label"] else "",
                                             _price(s["target"]),
                                             (": " + s["target_label"]) if s["target_label"] else ""))
    for n in notes:
        lines.append(n)
    src = {"plan": "the plan's entry",
           "price": "the latest price, %s the plan's entry" % ("above" if long else "below"),
           "limit": "your limit price"}[s["entry_from"]]
    lines.append("Sized at %s (%s). Risk %s a share (entry %s %s stop %s). Reward:risk %.2f."
                 % (_price(s["entry"]), src, _price(s["risk_per_share"]), _price(s["entry"]),
                    "minus" if long else "to", _price(s["stop"]), s["reward_risk"]))
    lines.append("")
    lines.append("Limits (whole shares; the smallest one wins):")
    for l in s["limits"]:
        lines.append("  %-13s %-62s %4d shares%s" % (l["name"], l["how"], l["shares"],
                                                      "  <- binds" if l["binds"] else ""))
    lines.append("")
    if order is None:
        lines.append("No order: " + s["refusal"])
        lines.append("Education and tooling, not financial advice.")
        return "\n".join(lines)
    lines.append("Size: %d shares of %s = %s at %s. Gross loss at the stop: %d x %s = %s."
                 % (s["qty"], s["symbol"], money(s["cost"]), _price(s["entry"]), s["qty"],
                    _price(s["risk_per_share"]), money(s["max_loss"])))
    if s["mis_leverage"] > 1:
        lines.append("Margin blocked: %s at %sx MIS leverage (cash only would need %s). A loss is on the full "
                     "%s, not on the margin." % (money(s["margin_required"]), _num(s["mis_leverage"]),
                                                 money(s["cost"]), money(s["cost"])))
    else:
        lines.append("Cash needed: %s (no leverage: \"mis_leverage\" is 1)." % money(s["margin_required"]))
    lines.append("Loss at the stop including costs: %s. Profit at the target %s gross, %s after costs. "
                 "Reward:risk %.2f gross, %s after costs."
                 % (money(s["max_loss_incl_costs"]), money(s["max_profit"]), money(s["profit_after_costs"]),
                    s["reward_risk"], ("%.2f" % s["net_reward_risk"]) if s["net_reward_risk"] is not None else "n/a"))
    lines.append("")
    lines.append("Costs for the round trip (rates as of 2026, check your broker's contract note):")
    lines.append("  %-18s %14s %14s" % ("", "at the target", "at the stop"))
    for key, label in COST_ROWS:
        lines.append("  %-18s %14s %14s" % (label, "Rs " + group_inr(s["costs_at_target"][key]),
                                            "Rs " + group_inr(s["costs_at_stop"][key])))
    lines.append("")
    lines.append("A stop is an order, not a promise: in a fast market it can fill beyond %s." % _price(s["stop"]))
    lines.append("")
    lines.append("Proposed order (Kite place_order fields, nothing has been placed):")
    how = "limit %s" % _price(order["price"]) if order["order_type"] == "LIMIT" else "market"
    lines.append("  %s %d %s %s, %s, %s, validity DAY, tag %s" % (
        order["transaction_type"], order["quantity"], order["exchange"], order["tradingsymbol"], order["product"],
        how, order["tag"]))
    stop_how = "%s trigger %s" % (order["stop_loss_order_type"], _price(order["stop_loss_trigger_price"]))
    if "stop_loss_price" in order:
        stop_how += ", limit %s" % _price(order["stop_loss_price"])
    lines.append("  then %s %s for the stop-loss, and a LIMIT %s at %s for the target"
                 % (order["exit_transaction_type"], stop_how, order["exit_transaction_type"],
                    _price(order["target_price"])))
    lines.append("  (Kite has no bracket order: two separate orders, and the second is not cancelled when the "
                 "first fills. You cancel the other leg.)")
    if s["flat_by"]:
        lines.append("Flat by %s IST: brokers square off MIS around 15:15 to 15:20 and charge for it. "
                     "Anything still open then gets closed (trader-in-alerts rings, trader-in-broker flatten)."
                     % s["flat_by"])
    lines.append("")
    lines.append("Next: trader-in-risk checks it, then trader-in-broker asks you yes or no.")
    lines.append("Education and tooling, not financial advice.")
    return "\n".join(lines)


# ---------------------------------------------------------------- weights mode (v1)

def normalise(rows, blocked=(), top=None):
    """Drop blocked and non-positive weights, keep the top N, renormalise to 100."""
    blocked = {str(b).upper() for b in (blocked or [])}
    dropped, keep, seen = [], [], set()
    for r in rows:
        if r["ticker"] in seen:
            raise SizeError("%s is listed twice in the weights" % r["ticker"])
        seen.add(r["ticker"])
        if r["ticker"] in blocked:
            dropped.append({"ticker": r["ticker"], "reason": "on your blocked list"})
        elif r["weight"] <= 0:
            dropped.append({"ticker": r["ticker"], "reason": "weight is zero or negative"})
        else:
            keep.append(dict(r))
    keep.sort(key=lambda r: -r["weight"])
    if top:
        for r in keep[top:]:
            dropped.append({"ticker": r["ticker"], "reason": "outside the top %d" % top})
        keep = keep[:top]
    total = sum(r["weight"] for r in keep)
    for r in keep:
        r["source_weight"] = r["weight"]
        r["weight"] = 100.0 * r["weight"] / total if total else 0.0
    return keep, dropped


def allocate(rows, investable, cap):
    """Exact (unrounded) rupees per symbol with the cap enforced.

    Proportional to weight; any stock over the cap is pinned at the cap and
    the rest of the money is shared over the others, repeated until no stock
    is over. Returns ({symbol: rupees}, set of capped symbols)."""
    alloc, capped = {}, set()
    active = [r for r in rows]
    money_left = investable
    while active:
        wsum = sum(r["weight"] for r in active)
        trial = {r["ticker"]: money_left * r["weight"] / wsum for r in active}
        over = [r for r in active if trial[r["ticker"]] > cap + EPS]
        if not over:
            alloc.update(trial)
            break
        for r in over:
            alloc[r["ticker"]] = cap
            capped.add(r["ticker"])
            money_left -= cap
        active = [r for r in active if r["ticker"] not in capped]
        if money_left <= EPS:
            for r in active:
                alloc[r["ticker"]] = 0.0
            break
    return alloc, capped


def round_to_unit(exact, capped, order, cap, unit):
    """Round to whole rupees (unit 1) or paise (unit 0.01) and keep the total.

    The total placed is the exact total rounded DOWN to the unit, so it never
    spends money you do not have. Each slice is rounded to the nearest unit,
    then the difference (usually one unit) goes to the biggest stock that is
    not capped, then the next, never pushing anyone over the cap."""
    def units(x):
        return int(math.floor(x / unit + EPS))

    cap_u = units(cap)
    total_u = units(sum(exact.values()))
    out = {}
    for t, v in exact.items():
        out[t] = cap_u if t in capped else int(math.floor(v / unit + 0.5 + EPS))
    diff = total_u - sum(out.values())
    takers = [t for t in order if t not in capped]
    guard = 0
    while diff != 0 and takers and guard < 100000:
        moved = False
        for t in takers:
            if diff == 0:
                break
            if diff > 0 and out[t] + 1 <= cap_u:
                out[t] += 1
                diff -= 1
                moved = True
            elif diff < 0 and out[t] > 0:
                out[t] -= 1
                diff += 1
                moved = True
        if not moved:
            break
        guard += 1
    return {t: round(u * unit, 2) for t, u in out.items()}


def whole_shares(amounts, prices, order, cap, cash):
    """Whole shares: floor each slice, then buy one more share at a time for the
    stock furthest below its slice while cash lasts and the cap holds."""
    shares = {}
    for t in order:
        shares[t] = int(math.floor(amounts[t] / prices[t] + EPS)) if amounts[t] > 0 else 0
    spent = sum(shares[t] * prices[t] for t in order)
    left = cash - spent
    while True:
        best, gap = None, None
        for t in order:
            p = prices[t]
            if p > left + EPS or (shares[t] + 1) * p > cap + EPS:
                continue
            g = amounts[t] - shares[t] * p
            if best is None or g > gap + EPS:
                best, gap = t, g
        if best is None:
            break
        shares[best] += 1
        left -= prices[best]
    return shares


def size(rows, cfg, budget=None, prices=None, top=None):
    """Weights mode. Pure function: weights + rules + prices -> the full sizing result (a dict).
    Whole shares only (Kite takes no rupee amounts), so every symbol needs a price."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    budget = float(budget if budget is not None else (c.get("budget") or 0))
    if budget <= 0:
        raise SizeError("no budget: pass --budget or set \"budget\" in trader-in/config.json")
    buf_pct = float(c.get("cash_buffer_pct", 10))
    cap_pct = float(c.get("max_position_pct", 25))
    min_order = float(c.get("min_order_inr", 500) or 0)
    if not 0 <= buf_pct < 100:
        raise SizeError("cash_buffer_pct must be between 0 and 100")
    if not 0 < cap_pct <= 100:
        raise SizeError("max_position_pct must be above 0 and at most 100")
    prices = prices or {}

    keep, dropped = normalise(rows, c.get("blocked"), top)
    if not keep:
        raise SizeError("nothing to size: no weights left after the blocked list")

    cash_buffer = round(budget * buf_pct / 100.0, 2)
    investable = round(budget - cash_buffer, 2)
    cap = round(budget * cap_pct / 100.0, 2)

    missing = [r["ticker"] for r in keep if not prices.get(r["ticker"])]
    if missing:
        raise SizeError("whole shares need a price for: %s (add them to trader-in/prices.json, "
                        "e.g. with trader-in-alerts: alerts.py quote %s --write)"
                        % (", ".join(missing), " ".join(missing)))

    while True:
        live = [dict(r) for r in keep]
        tot = sum(r["source_weight"] for r in live)
        for r in live:
            r["weight"] = 100.0 * r["source_weight"] / tot
        exact, capped = allocate(live, investable, cap)
        order = [r["ticker"] for r in sorted(live, key=lambda r: -exact[r["ticker"]])]
        amounts = round_to_unit(exact, capped, order, cap, 0.01)
        shares = whole_shares(amounts, prices, order, cap, sum(amounts.values()))
        amounts = {t: round(shares[t] * prices[t], 2) for t in order}
        small = [r for r in live if amounts[r["ticker"]] < min_order - EPS]
        if not small:
            break
        worst = min(small, key=lambda r: (r["source_weight"], r["ticker"]))
        if shares[worst["ticker"]] == 0 and prices.get(worst["ticker"], 0) > 0:
            reason = ("one share costs %s, more than its slice; it cannot be bought in whole shares"
                      % money(prices[worst["ticker"]]))
        else:
            reason = "its slice (%s) is under your %s minimum order" % (money(amounts[worst["ticker"]]),
                                                                        money(min_order))
        dropped.append({"ticker": worst["ticker"], "reason": reason})
        keep = [r for r in keep if r["ticker"] != worst["ticker"]]
        if not keep:
            raise SizeError("every slice is under your minimum order; raise the budget or hold fewer stocks")

    positions = []
    for r in sorted(live, key=lambda r: -r["weight"]):
        t = r["ticker"]
        positions.append({"ticker": t, "name": r["name"], "weight": round(r["weight"], 2),
                          "source_weight": r["source_weight"], "inr": amounts[t], "capped": t in capped,
                          "price": prices[t], "shares": shares[t]})
    invested = round(sum(p["inr"] for p in positions), 2)
    return {
        "budget": budget, "cash_buffer_pct": buf_pct, "cash_buffer": cash_buffer,
        "investable": investable, "max_position_pct": cap_pct, "cap": cap,
        "min_order_inr": min_order, "exchange": str(c.get("exchange") or "NSE").upper(),
        "positions": positions, "invested": invested,
        "idle": round(investable - invested, 2), "dropped": dropped,
    }


def orders_from(result, cfg=None, source=""):
    """Weights mode: proposed buy orders, one per position, Kite order-API fields (market, MIS, DAY)."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    out = []
    for p in result["positions"]:
        if p["shares"] <= 0:
            continue
        why = "%.2f%% of the split" % p["weight"]
        if source:
            why = "%s, weights from %s" % (why, source)
        if p["capped"]:
            why += "; capped at %s%% of the %s budget" % (_num(result["max_position_pct"]), money(result["budget"]))
        out.append({"exchange": result["exchange"], "tradingsymbol": p["ticker"], "transaction_type": "BUY",
                    "quantity": int(p["shares"]), "product": str(c.get("product") or "MIS").upper(),
                    "order_type": "MARKET", "validity": "DAY", "variety": "regular", "tag": TAG, "why": why})
    return out


def report(result, orders, source=""):
    """Weights mode table."""
    r = result
    lines = []
    if source:
        lines.append("Weights from: %s" % source)
    lines.append("Budget %s, cash buffer %s%% = %s, investing %s, cap %s%% = %s per stock"
                 % (money(r["budget"]), _num(r["cash_buffer_pct"]), money(r["cash_buffer"]),
                    money(r["investable"]), _num(r["max_position_pct"]), money(r["cap"])))
    lines.append("")
    lines.append("%-12s %-24s %8s %14s %11s %8s  note" % ("symbol", "name", "weight", "rupees", "price", "shares"))
    for p in r["positions"]:
        row = "%-12s %-24s %7.2f%% %14s %11s %8d" % (p["ticker"], (p["name"] or "")[:24], p["weight"],
                                                     "Rs " + group_inr(p["inr"]), group_inr(p["price"]), p["shares"])
        if p["capped"]:
            row += "  capped at %s%%" % _num(r["max_position_pct"])
        lines.append(row)
    lines.append("%-12s %-24s %8s %14s" % ("", "invested", "", "Rs " + group_inr(r["invested"])))
    lines.append("%-12s %-24s %8s %14s" % ("", "cash buffer", "", "Rs " + group_inr(r["cash_buffer"])))
    lines.append("%-12s %-24s %8s %14s" % ("", "left idle", "", "Rs " + group_inr(r["idle"])))
    if r["idle"] >= 1:
        lines.append("")
        lines.append("Left idle %s: %s" % (money(r["idle"]), (
            "every stock is at its cap; add stocks or raise max_position_pct"
            if all(p["capped"] for p in r["positions"]) else "whole shares do not divide evenly")))
    for d in r["dropped"]:
        lines.append("Dropped %s: %s" % (d["ticker"], d["reason"]))
    lines.append("")
    lines.append("Proposed orders (Kite place_order fields, nothing has been placed):")
    for o in orders:
        lines.append("  %s %d %s %s, %s, %s, %s" % (o["transaction_type"], o["quantity"], o["exchange"],
                                                    o["tradingsymbol"], o["product"], o["order_type"], o["validity"]))
    lines.append("")
    lines.append("These buys have no stop. trader-in-risk blocks them while \"require_stop\" is true and applies "
                 "your intraday limits to every buy. They are MIS: squared off by the broker around 15:15.")
    lines.append("Next: trader-in-risk checks every order, then trader-in-broker asks you yes or no for each one.")
    lines.append("Education and tooling, not financial advice.")
    return "\n".join(lines)


# ---------------------------------------------------------------- orders file

def write_orders(path, orders, cfg, source="", now_utc=None):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    doc = {
        "created_by": "trader-in-budget",
        "created_at": utc_iso(now_utc),
        "status": "proposed",
        "paper": bool(cfg.get("paper", True)),
        "broker": cfg.get("broker", "zerodha"),
        "currency": "INR",
        "note": ("Proposals only. Nothing is placed until trader-in-risk passes each order "
                 "and you say yes to it in the chat."),
        "source": source,
        "orders": orders,
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- main

def run_plan(a, cfg):
    now = parse_now(a.now)
    today = to_ist(now).date().isoformat()
    plan = read_json(a.plan, "plan (run trader-in-exit first, or use --weights for a split)")
    limit = None
    if a.limit is not None:
        if a.limit == "plan":
            limit = _f((plan or {}).get("entry"))
        else:
            limit = _f(a.limit)
            if limit is None or limit <= 0:
                raise SizeError("--limit wants a price, like --limit 1227.80")
    sym = str((plan or {}).get("symbol") or "").upper()
    for suf in (".NS", ".BO"):
        if sym.endswith(suf):
            sym = sym[:-len(suf)]
    notes, price = [], None
    ppath = a.prices or ("trader-in/prices.json" if os.path.exists("trader-in/prices.json") else None)
    if ppath and limit is None and sym:
        pdoc = read_json(ppath, "prices")
        p, t, fresh = fresh_price(pdoc, sym, now)
        long = str((plan or {}).get("side") or "buy").lower() == "buy"
        if p is not None and fresh:
            price = p
            worse = (tick_round(p) > tick_round(_f(plan.get("entry")) or 0)) if long else \
                (tick_round(p) < tick_round(_f(plan.get("entry")) or 0))
            if worse:
                notes.append("%s last %s (as of %s IST) is %s the plan's entry %s, so the risk "
                             "is bigger: sized at %s." % (sym, _price(p), to_ist(t).strftime("%H:%M"),
                                                          "above" if long else "below",
                                                          _price(plan.get("entry")), _price(p)))
        elif p is not None:
            notes.append("%s in %s is %s: not used (older than %d minutes). Sized at the plan's entry."
                         % (sym, ppath, ("from " + to_ist(t).strftime("%Y-%m-%d %H:%M") + " IST")
                            if t else "undated", FRESH_MINUTES))
    cash = None
    if a.portfolio and os.path.exists(a.portfolio):
        pf = read_json(a.portfolio, "portfolio")
        cash = _f(pf.get("cash")) if isinstance(pf, dict) else None
    s = size_trade(plan, cfg, a.budget, limit, price, cash, today)
    order = bracket_order(s)
    if order and a.write:
        src = "trader-in/plan.json (%s %s %s)" % (s["symbol"], s["setup"] or "plan", s["date"] or today)
        write_orders(a.write, [order], cfg, src, now)
    if a.json:
        print(json.dumps({"sizing": s, "orders": [order] if order else [], "notes": notes}, indent=2))
    else:
        print(plan_report(s, order, notes))
        if order and a.write:
            print("Wrote 1 proposed order (with its stop-loss and target legs) to %s" % a.write)
    return 0 if order else 1


def run_weights(a, cfg):
    source = ""
    if a.weights:
        rows = parse_weights(weights_from_arg(a.weights))
    else:
        data = read_json(a.targets, "weights file")
        rows = parse_weights(data)
        if isinstance(data, dict):
            source = data.get("source", "")
    prices = load_prices(a.prices)
    if not prices and os.path.exists("trader-in/prices.json") and not a.prices:
        prices = load_prices("trader-in/prices.json")
    result = size(rows, cfg, a.budget, prices, a.top)
    orders = orders_from(result, cfg, source)
    if a.write:
        write_orders(a.write, orders, cfg, source, parse_now(a.now))
    if a.json:
        print(json.dumps({"result": result, "orders": orders}, indent=2))
    else:
        print(report(result, orders, source))
        if a.write:
            print("Wrote %d proposed orders to %s" % (len(orders), a.write))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Size an intraday trade to your budget and max loss (trader-in-budget).")
    ap.add_argument("--plan", default="trader-in/plan.json", help="the trade plan (default trader-in/plan.json)")
    ap.add_argument("--config", default="trader-in/config.json", help="rules (default trader-in/config.json)")
    ap.add_argument("--budget", type=float, help="override the budget in the config (Rs)")
    ap.add_argument("--limit", nargs="?", const="plan", metavar="PRICE",
                    help="a limit order instead of market, at the plan's entry or at PRICE")
    ap.add_argument("--prices", help="prices JSON (default trader-in/prices.json if it exists)")
    ap.add_argument("--portfolio", default="trader-in/portfolio.json",
                    help="your account; its cash caps the size if it exists")
    ap.add_argument("--now", help="pretend it is this IST time, e.g. \"2026-10-21 10:15\"")
    ap.add_argument("--write", nargs="?", const="trader-in/orders.json", metavar="PATH",
                    help="write the proposed order (default trader-in/orders.json)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of the report")
    g = ap.add_argument_group("weights mode (split a budget across a list, whole shares)")
    g.add_argument("--weights", help="inline weights: RELIANCE=30.67,TCS=17.56")
    g.add_argument("--targets", help="a weights file: {\"weights\": [{\"ticker\", \"weight\"}]}")
    g.add_argument("--top", type=int, help="keep only the N biggest weights")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
        if a.weights or a.targets:
            return run_weights(a, cfg)
        if a.top:
            raise SizeError("--top works with --weights or --targets")
        return run_plan(a, cfg)
    except SizeError as e:
        print("size.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
