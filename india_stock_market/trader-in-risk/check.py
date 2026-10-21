#!/usr/bin/env python3
"""Pre-trade risk check for trader-in-risk (Indian equities, NSE/BSE, intraday MIS). Standard library only, no network.

Reads the proposed orders (trader-in/orders.json) and checks every one against
your rules (trader-in/config.json), your account (trader-in/portfolio.json),
prices (trader-in/prices.json) and what was placed today (trader-in/state/broker.json).
Each order gets PASS or BLOCK with the reasons. Orders are checked in file
order as if each PASS had filled, so buys that are fine one by one but break
a limit together are caught.

    python3 check.py                                 # the trader-in/ files, writes trader-in/state/risk.json
    python3 check.py --now "2026-10-19 10:15"        # pin the clock (IST)
    python3 check.py --orders trader-in/orders.json --json
    python3 check.py --no-write                      # check without recording the verdicts

Orders use the Zerodha Kite field names (exchange, tradingsymbol, transaction_type, quantity,
product, order_type, price, trigger_price, validity, variety), as trader-in-budget writes them,
plus optional stop_loss_trigger_price / target_price legs and a "plan" note.

Entries and exits. An ENTRY opens or adds to a position (a buy, or a sell
that would go short). An EXIT only reduces what you hold. Getting out must
always be possible: an exit is checked for format, asset and short sales
only; every other rule turns into a warning for it.

What blocks an order (every order):

  format        missing symbol, side not BUY/SELL, quantity not a whole number above 0, an unknown
                order type, a LIMIT or SL order without a price, an SL / SL-M order without a trigger
                price, an unknown variety or validity
  intraday      product other than MIS while "intraday_only": true (CNC delivery and NRML are not
                part of this pack: it is a day-trading tool with no overnight holding)
  asset         futures and options (F&O symbols) unless "allow_fno": true; anything that is not an
                NSE/BSE cash-equity trading symbol
  short         selling more than you hold, unless "allow_short": true (MIS short sales are legal on
                the exchange, off by default here)

What blocks an entry (on top):

  blocked       a symbol on your "blocked" list
  size          under min_order_inr, over max_order_inr
  position      the stock would be over max_position_pct of the account
  cash/margin   the margin the order needs (value / mis_leverage, leverage 1 = cash only) is more than
                your cash, or leaves less than the cash buffer
  circuit       a known price band (price_band_pct and a previous close in the order's plan or in
                prices.json) puts the entry or the target within 1 % of the upper or lower circuit
                limit, or beyond it. No band known: it says so and notes it unchecked
  duplicate     the same symbol and side twice in this batch, or already placed today
  daily limit   max_orders_per_day orders placed today
  stop          no stop while "require_stop": true (stop_loss_trigger_price or the plan's stop); a
                stop on the wrong side of the entry
  loss          quantity x (entry - stop) over max_loss_per_trade_inr. The entry is the limit price for
                a limit order, else the WORSE for the trade of the plan's entry and a fresh price
                (under 15 minutes old), so a stale plan cannot understate the risk. Costs are added
                as a warning, not a block
  reward:risk   (target - entry) / (entry - stop) under min_reward_risk
  net r:r       the same after round-trip intraday costs (brokerage, STT, exchange, SEBI, GST, stamp),
                under min_net_reward_risk
  daily loss    the max losses at the stops of today's entries plus this one
                over max_daily_loss_inr (win or lose, each counts in full)
  trades        max_trades_per_day entries already placed today
  window        before no_entries_before (09:20) or after no_entries_after (14:45) IST, at or after
                flat_by (15:10), or the market is closed (weekend, NSE holiday, Muhurat evening,
                outside 09:15 to 15:30). There is no early-close day on NSE

There is no pattern-day-trader rule in India and no wash-sale rule, so there is no pdt guard.

Exit code 0 when every order passes, 1 when any order is blocked.
The verdicts go to trader-in/state/risk.json with a fingerprint of each order
(the same function as trader-in-broker/ticket.py), so trader-in-broker only
shows an order as ready if THIS exact order passed today.
Education and tooling, not financial advice.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import sys

DEFAULT_COSTS = {   # intraday equity, rates as of 2026: check your broker's contract note
    "brokerage_flat": 20.0, "brokerage_pct": 0.03, "stt_sell_pct": 0.025, "exchange_txn_pct": 0.00297,
    "exchange_txn_pct_bse": 0.00375, "sebi_pct": 0.0001, "gst_pct": 18.0, "stamp_buy_pct": 0.003,
}
DEFAULTS = {
    "budget": None, "cash_buffer_pct": 10, "max_position_pct": 75, "max_order_inr": 80000,
    "min_order_inr": 500, "max_loss_per_trade_inr": 500, "max_daily_loss_inr": 1500, "max_trades_per_day": 3,
    "max_orders_per_day": 10, "min_reward_risk": 1.0, "min_net_reward_risk": 0.8, "require_stop": True,
    "no_entries_before": "09:20", "no_entries_after": "14:45", "flat_by": "15:10",
    "exchange": "NSE", "product": "MIS", "intraday_only": True, "mis_leverage": 1, "price_band_pct": None,
    "band_proximity_pct": 1.0, "paper": True, "blocked": [], "allow_fno": False, "allow_short": False,
}
# The fields that identify an order. Same list and same algorithm as trader-in-broker/ticket.py.
ORDER_FIELDS = ("exchange", "tradingsymbol", "transaction_type", "quantity", "order_type", "product",
                "validity", "variety", "price", "trigger_price")
PRICE_FIELDS = ("price", "trigger_price", "stop_loss_trigger_price", "stop_loss_price", "target_price")
ORDER_TYPES = {"MARKET", "LIMIT", "SL", "SL-M"}
VALIDITIES = {"DAY", "IOC", "TTL"}
VARIETIES = {"regular", "amo", "co", "iceberg", "auction"}
EXCHANGES = {"NSE", "BSE"}
SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9&\-]{0,19}$")
FNO = (re.compile(r"^[A-Z&\-]+\d{2}[A-Z]{3}(FUT|\d+(CE|PE))$"),      # NIFTY26OCTFUT, NIFTY26OCT24500CE
       re.compile(r"^[A-Z&\-]+\d{2}[1-9OND]\d{2}\d+(CE|PE)$"))        # NIFTY2610824500CE (weekly)
HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
TICK = 0.05
CENT = 0.005
FRESH_MINUTES = 15
REF_WORDS = {"plan": "the plan's entry", "price": "the latest price", "limit": "the limit price",
             "trigger": "the trigger price", "stale price": "an old price"}

# NSE equity-segment trading holidays. CHECK THIS LIST against the NSE holiday circular every year
# (https://www.nseindia.com/resources/exchange-communication-holidays); lunar-calendar dates move.
# trader-in/holidays.json ({"YYYY-MM-DD": "name"}) adds to / overrides it. No early closes on NSE.
NSE_HOLIDAYS = {
    "2026-01-26": "Republic Day",
    "2026-03-03": "Holi",
    "2026-03-26": "Shri Ram Navami",
    "2026-03-31": "Shri Mahavir Jayanti",
    "2026-04-03": "Good Friday",
    "2026-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2026-05-01": "Maharashtra Day",
    "2026-05-28": "Bakri Id",
    "2026-06-26": "Muharram",
    "2026-09-14": "Ganesh Chaturthi",
    "2026-10-02": "Mahatma Gandhi Jayanti",
    "2026-10-20": "Dussehra",
    "2026-11-10": "Diwali-Balipratipada",
    "2026-11-24": "Prakash Gurpurb Sri Guru Nanak Dev",
    "2026-12-25": "Christmas",
    # 2027: only the fixed-date holidays that fall on a weekday. The rest of 2027 must come from the NSE
    # circular or trader-in/holidays.json (2027-05-01, 08-15, 10-02 and 12-25 are weekend days anyway).
    "2027-01-26": "Republic Day",
    "2027-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
}
MUHURAT = {"2026-11-08": "Diwali Laxmi Pujan: Muhurat trading only (a short evening session), not a normal day"}
CALENDAR_YEARS = (2026, 2027)
OPEN = datetime.time(9, 15)
CLOSE = datetime.time(15, 30)
IST = datetime.timedelta(hours=5, minutes=30)   # fixed offset, India has no daylight saving


class RiskError(Exception):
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
        raise RiskError("--now wants a time like \"2026-10-19 10:15\" (IST) or ...Z (UTC)")
    if dt.tzinfo is None:
        return ist_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def parse_utc(text):
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = (dt - dt.utcoffset()).replace(tzinfo=None)
    return dt


def load_holidays(path="trader-in/holidays.json"):
    """The built-in NSE list plus the optional {"YYYY-MM-DD": "name"} file."""
    out = dict(NSE_HOLIDAYS)
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                extra = json.load(fh)
        except (ValueError, OSError) as e:
            raise RiskError("%s is not valid JSON: %s" % (path, e))
        if isinstance(extra, dict):
            out.update({str(k): str(v) for k, v in extra.items()})
    return out


def trading_day(d, holidays=None):
    """(is_trading_day, reason). Weekends, Muhurat evening and the NSE holiday list."""
    holidays = NSE_HOLIDAYS if holidays is None else holidays
    if d.isoformat() in MUHURAT:
        return False, MUHURAT[d.isoformat()]
    if d.weekday() >= 5:
        return False, "weekend"
    name = holidays.get(d.isoformat())
    if name:
        return False, "NSE holiday: " + name
    return True, ""


def hhmm(value, key):
    """"09:20" -> time(9, 20); None or "" -> None (that bound is off)."""
    if value in (None, "", False):
        return None
    m = HHMM.match(str(value).strip())
    if not m:
        raise RiskError("%s must be an IST time like \"09:20\", got %r" % (key, value))
    return datetime.time(int(m.group(1)), int(m.group(2)))


def window_check(now_ist, c, holidays=None):
    """Reasons an entry cannot be placed now (IST). Empty when the window is off."""
    before = hhmm(c.get("no_entries_before"), "no_entries_before")
    after = hhmm(c.get("no_entries_after"), "no_entries_after")
    flat = hhmm(c.get("flat_by"), "flat_by")
    if before is None and after is None and flat is None:
        return [], []
    warns = []
    d, t = now_ist.date(), now_ist.time().replace(second=0, microsecond=0)
    if d.year not in CALENDAR_YEARS:
        warns.append("the holiday list covers %s only: check nseindia.com for %s"
                     % (" and ".join(map(str, CALENDAR_YEARS)), d.isoformat()))
    elif d.year == 2027:
        warns.append("the 2027 holiday list has only the fixed-date holidays: check the NSE circular or add "
                     "the rest to trader-in/holidays.json")
    ok, why = trading_day(d, holidays)
    stamp = now_ist.strftime("%a %Y-%m-%d %H:%M")
    if not ok:
        return ["window: the market is closed today (%s, %s IST)" % (why, stamp)], warns
    if t < OPEN or now_ist.time() >= CLOSE:
        return ["window: the market is closed (%s IST; the session is %s to %s)"
                % (stamp, OPEN.strftime("%H:%M"), CLOSE.strftime("%H:%M"))], warns
    if before is not None and t < before:
        return ["window: no new entries before %s IST (it is %s)" % (before.strftime("%H:%M"),
                                                                    t.strftime("%H:%M"))], warns
    if after is not None and t > after:
        return ["window: no new entries after %s IST (it is %s)" % (after.strftime("%H:%M"),
                                                                   t.strftime("%H:%M"))], warns
    if flat is not None and t >= flat:
        return ["window: it is %s IST, past your flat-by time %s: brokers square off MIS around 15:15 to 15:20"
                % (t.strftime("%H:%M"), flat.strftime("%H:%M"))], warns
    return [], warns


# ---------------------------------------------------------------- files and helpers

def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise RiskError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise RiskError("%s is not valid JSON: %s" % (path, e))


def fingerprint(order):
    """Same function in trader-in-broker/ticket.py: the exact order that was checked."""
    core = {k: order[k] for k in ORDER_FIELDS if k in order and order[k] is not None}
    blob = json.dumps(core, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _group(x, decimals=2):
    s = "%.*f" % (decimals, abs(x))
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
    return ("-" if x < 0 and float(s) != 0 else "") + whole + (("." + frac) if frac else "")


def money(x):
    """Rs 50, Rs 2,913.44, Rs 12,34,567.50 (Indian digit grouping)."""
    x = float(x)
    if abs(x - round(x)) < 0.005:
        return "Rs " + _group(round(x), 0)
    return "Rs " + _group(x, 2)


def _tick(x):
    """A price to the Rs 0.05 tick, half up (1227.825 -> 1227.85)."""
    import math
    return round(math.floor(round(float(x) / TICK, 2) + 0.5 + 1e-9) * TICK, 2)


def _p(x):
    return "%.2f" % float(x)


def trade_costs(buy_price, sell_price, qty, costs=None, exchange="NSE"):
    """Round-trip intraday costs in Rs, itemised (see trader-in-budget). Rates as of 2026."""
    c = dict(DEFAULT_COSTS)
    c.update(costs or {})
    buy_t, sell_t = buy_price * qty, sell_price * qty
    flat, pct = float(c["brokerage_flat"]), float(c["brokerage_pct"]) / 100.0
    brokerage = min(flat, buy_t * pct) + min(flat, sell_t * pct)
    stt = sell_t * float(c["stt_sell_pct"]) / 100.0
    key = "exchange_txn_pct_bse" if str(exchange).upper() == "BSE" else "exchange_txn_pct"
    exch = (buy_t + sell_t) * float(c[key]) / 100.0
    sebi = (buy_t + sell_t) * float(c["sebi_pct"]) / 100.0
    gst = (brokerage + exch + sebi) * float(c["gst_pct"]) / 100.0
    stamp = buy_t * float(c["stamp_buy_pct"]) / 100.0
    return {"brokerage": round(brokerage, 2), "stt": round(stt, 2), "exchange": round(exch, 2),
            "sebi": round(sebi, 2), "gst": round(gst, 2), "stamp": round(stamp, 2),
            "total": round(brokerage + stt + exch + sebi + gst + stamp, 2)}


def account(cfg, portfolio, prices):
    """Starting account: cash and position values. No portfolio = a fresh
    account funded with the budget."""
    warnings = []
    if portfolio is None:
        budget = _f(cfg.get("budget"))
        if not budget:
            raise RiskError("no trader-in/portfolio.json and no budget in the config: "
                            "nothing to check the orders against")
        return {"cash": budget, "shares": {}, "values": {}}, warnings
    cash = _f(portfolio.get("cash"))
    if cash is None:
        raise RiskError("portfolio.json needs a \"cash\" number")
    shares, values = {}, {}
    for p in portfolio.get("positions", []):
        t = str(p.get("ticker") or p.get("symbol") or p.get("tradingsymbol") or "").upper()
        if not t:
            continue
        n = _f(p.get("shares", p.get("qty", p.get("quantity"))))
        if n is None:
            n = sum(_f(l.get("shares")) or 0 for l in p.get("lots", []))
        shares[t] = shares.get(t, 0) + n
        if prices.get(t):
            values[t] = shares[t] * prices[t]
        else:
            basis = sum(_f(l.get("cost")) or 0 for l in p.get("lots", []))
            values[t] = basis
            warnings.append("no price for %s: valued at its cost basis %s" % (t, money(basis)))
    return {"cash": cash, "shares": shares, "values": values}, warnings


def rec_day(rec):
    return str(rec.get("date") or str(rec.get("at", ""))[:10])


def rec_is_entry(rec):
    """trader-in-broker logs the kind trader-in-risk gave; older records: a buy is an entry."""
    k = rec.get("kind")
    if k:
        return k == "entry"
    return str(rec.get("side", "")).lower() == "buy"


def placed_today(state, today):
    """Orders recorded as placed today by trader-in-broker."""
    out = []
    for rec in (state or {}).get("orders", []):
        if rec.get("status") == "placed" and rec_day(rec) == today:
            out.append(rec)
    return out


def band_limits(prev_close, band_pct):
    """(lower, upper) circuit prices on the tick for a previous close and a band in percent."""
    import math
    up = math.floor(round(prev_close * (1 + band_pct / 100.0) / TICK, 4)) * TICK
    lo = math.ceil(round(prev_close * (1 - band_pct / 100.0) / TICK, 4)) * TICK
    return round(lo, 2), round(up, 2)


# ---------------------------------------------------------------- the check

def check(orders, cfg, portfolio=None, prices=None, state=None, today=None, now=None, price_times=None,
          holidays=None, prev_closes=None):
    """Pure function. Returns {"results": [...], "pass": n, "block": n, "warnings": [...]}.

    now          naive UTC (default: the real clock); its IST date is "today"
    price_times  {SYM: naive UTC time of that price}; None = every price counts as fresh
    prev_closes  {SYM: previous close}, for the circuit-band check"""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    prices = {str(k).upper(): float(v) for k, v in (prices or {}).items() if _f(v)}
    prev_closes = {str(k).upper(): float(v) for k, v in (prev_closes or {}).items() if _f(v)}
    now_utc = now or parse_now(None)
    now_ist = to_ist(now_utc)
    today = today or now_ist.date().isoformat()
    acct, top_warn = account(c, portfolio, prices)
    blocked = {str(b).upper() for b in c.get("blocked") or []}
    done_today = placed_today(state, today)
    count_today = len(done_today)
    entries_today = [r for r in done_today if rec_is_entry(r)]
    loss_today = 0.0
    for r in entries_today:
        ml = _f(r.get("max_loss"))
        if ml is None:
            top_warn.append("an entry placed today (%s %s) has no max loss in the log; not counted in "
                            "the daily loss" % (r.get("side"), r.get("symbol")))
        else:
            loss_today += ml
    placed_keys = {(str(r.get("symbol", "")).upper(), str(r.get("side", "")).lower()) for r in done_today}
    win_reasons, win_warns = window_check(now_ist, c, holidays)
    lev = _f(c.get("mis_leverage")) or 1.0
    seen = set()
    results = []
    batch_entries, batch_loss = 0, 0.0
    if not c.get("paper", True):
        top_warn.append("LIVE account (\"paper\": false): these orders use real money")
    if lev > 1:
        top_warn.append("MIS leverage %sx is on: a loss is on the full position value, not on the margin" % _num(lev))
    top_warn.extend(win_warns)

    def fresh(sym):
        if sym not in prices:
            return None
        if price_times is None:
            return prices[sym]
        t = price_times.get(sym)
        if t is None:
            return None
        age = (now_utc - t).total_seconds()
        return prices[sym] if -60 <= age <= FRESH_MINUTES * 60 else None

    for i, o in enumerate(orders, 1):
        reasons, warns, info = [], [], []
        later = []                       # entry-only reasons, turned into warnings for an exit
        sym = str(o.get("tradingsymbol", o.get("symbol", ""))).strip().upper()
        side = str(o.get("transaction_type", o.get("side", ""))).strip().upper()
        sidel = side.lower()
        typ = str(o.get("order_type", "MARKET")).strip().upper()
        product = str(o.get("product", "MIS")).strip().upper()
        validity = str(o.get("validity", "DAY")).strip().upper()
        variety = str(o.get("variety", "regular")).strip().lower()
        exch = str(o.get("exchange", c.get("exchange") or "NSE")).strip().upper()
        qty = o.get("quantity")
        plan = o.get("plan") if isinstance(o.get("plan"), dict) else {}
        value = None

        # format
        if not sym:
            reasons.append("format: no tradingsymbol")
        if side not in ("BUY", "SELL"):
            reasons.append("format: transaction_type must be BUY or SELL, got %r" % o.get("transaction_type"))
        q = _f(qty)
        if q is None or q <= 0 or abs(q - round(q)) > 1e-9:
            reasons.append("format: quantity must be a whole number of shares above 0, got %r" % qty)
            q = None
        if exch not in EXCHANGES:
            reasons.append("format: exchange must be NSE or BSE, got %r" % o.get("exchange"))
        for k in PRICE_FIELDS:
            if o.get(k) is not None:
                v = _f(o.get(k))
                if v is None or v <= 0:
                    reasons.append("format: %s must be a positive number, got %r" % (k, o.get(k)))
                elif abs(v / TICK - round(v / TICK)) > 0.02:
                    warns.append("%s %s is not on the Rs 0.05 tick: the exchange will reject it" % (k, _p(v)))
        if typ not in ORDER_TYPES:
            reasons.append("format: unknown order_type %r (MARKET, LIMIT, SL or SL-M)" % typ)
        if validity not in VALIDITIES:
            reasons.append("format: unknown validity %r" % validity)
        if variety not in VARIETIES:
            reasons.append("format: unknown variety %r" % variety)
        elif variety != "regular":
            warns.append("variety %s: check every leg before you say yes (this pack plans regular orders)" % variety)
        if typ in ("LIMIT", "SL") and o.get("price") is None:
            reasons.append("format: a %s order needs a price" % typ)
        if typ in ("SL", "SL-M") and o.get("trigger_price") is None:
            reasons.append("format: a %s order needs a trigger_price" % typ)

        # intraday rule (replaces the US pattern-day-trader guard)
        if c.get("intraday_only", True) and product != "MIS":
            reasons.append("intraday: product %s is not MIS. This pack day-trades only and holds nothing overnight "
                           "(\"intraday_only\": true); CNC delivery and NRML are not part of it" % product)

        # asset
        if sym and any(p.match(sym) for p in FNO):
            if not c.get("allow_fno"):
                reasons.append("asset: %s is a futures or options contract; F&O has lot sizes and "
                               "margins this pack does not handle (\"allow_fno\": false)" % sym)
            else:
                warns.append("F&O order: options can lose 100%% of what you pay, futures far more")
        elif sym and not SYMBOL.match(sym):
            reasons.append("asset: %s does not look like an NSE/BSE trading symbol; "
                           "this pack trades cash-segment equities only" % sym)

        # the reference price: what one share costs to get in
        long = side == "BUY"
        plan_entry = _f(plan.get("entry"))
        live = fresh(sym)
        ref, ref_from = None, None
        if typ in ("LIMIT", "SL"):
            ref, ref_from = _f(o.get("price")), "limit"
        elif typ == "SL-M":
            ref, ref_from = _f(o.get("trigger_price")), "trigger"
        if ref is None:
            cands = [(p, w) for p, w in ((plan_entry, "plan"), (live, "price")) if p]
            if cands:
                # the worse price for the trade: higher for a buy, lower for a short sale
                ref, ref_from = (max if long else min)(cands, key=lambda x: x[0])
                ref = _tick(ref)
                if live and ref_from == "price" and plan_entry and abs(live - plan_entry) > CENT:
                    info.append("%s last %s is %s the plan's entry %s: the risk is measured from %s"
                                % (sym, _p(ref), "above" if live > plan_entry else "below", _p(plan_entry), _p(ref)))
            elif sym in prices:
                ref, ref_from = prices[sym], "stale price"
        if plan_entry and live is None and sym in prices and price_times is not None and typ == "MARKET":
            warns.append("the %s price in trader-in/prices.json is older than %d minutes: not used"
                         % (sym, FRESH_MINUTES))
        if q and ref:
            value = q * ref

        # entry or exit
        held = acct["shares"].get(sym, 0.0)
        held_value = acct["values"].get(sym, 0.0)
        exiting = False
        if side == "SELL" and held > 1e-9 and q is not None:
            exiting = q <= held + 1e-9
        elif side == "BUY" and held < -1e-9 and q is not None:
            exiting = q <= -held + 1e-9
        kind = "exit" if exiting else "entry"
        if kind == "entry" and value is None and q:
            later.append("price: no price for %s to size a %d-share order; add it to "
                         "trader-in/prices.json (trader-in-alerts: alerts.py quote %s --write)" % (sym, q, sym))

        # blocked list and size
        if sym in blocked:
            later.append("blocked: %s is on your blocked list" % sym)
        if value is not None:
            if value < float(c.get("min_order_inr") or 0) - CENT:
                later.append("size: %s is under your %s minimum order" % (money(value), money(c["min_order_inr"])))
            if c.get("max_order_inr") and value > float(c["max_order_inr"]) + CENT:
                later.append("size: %s is over your %s max order" % (money(value), money(c["max_order_inr"])))

        # account effects, simulated in order
        cash = acct["cash"]
        total = cash + sum(acct["values"].values())
        buffer_inr = total * float(c.get("cash_buffer_pct") or 0) / 100.0
        if value is not None and kind == "entry":
            margin = value / lev
            after_cash = cash - margin
            if after_cash < -CENT:
                later.append("cash: needs %s margin (%s order at %sx MIS leverage) but only %s cash"
                             % (money(margin), money(value), _num(lev), money(cash)))
            elif after_cash < buffer_inr - CENT:
                later.append("cash: leaves %s cash, under your %s%% buffer of %s"
                             % (money(max(after_cash, 0)), _pct(c["cash_buffer_pct"]), money(buffer_inr)))
            pos_after = held_value + value if long else value
            limit = total * float(c.get("max_position_pct") or 100) / 100.0
            if total > 0 and pos_after > limit + CENT:
                later.append("position: %s would be %s, %.1f%% of the %s account, over your %s%% cap"
                             % (sym, money(pos_after), 100.0 * pos_after / total, money(total),
                                _pct(c["max_position_pct"])))
        if side == "SELL" and sym and kind == "entry":
            over = (q > held + 1e-9) if q is not None else held <= 0
            if over and not c.get("allow_short"):
                reasons.append("short: selling more %s than you hold (%s shares); short selling is off "
                               "(\"allow_short\": false). If you bought it, record the fill first (ticket.py fill)"
                               % (sym, _num(held)))

        # day-trade checks: stop, loss, reward:risk, circuit band, daily loss, trades, window
        max_loss = risk_ps = rr = net_rr = stop = target = None
        loss_costs = None
        if kind == "entry" and side in ("BUY", "SELL"):
            leg_stop = _f(o.get("stop_loss_trigger_price"))
            plan_stop = _f(plan.get("stop", o.get("stop")))
            stop = leg_stop if leg_stop else plan_stop
            target = _f(o.get("target_price")) or _f(plan.get("target", o.get("target")))
            if leg_stop and plan_stop and abs(leg_stop - plan_stop) > CENT:
                warns.append("the order's stop %s differs from the plan's stop %s: the order's is the one "
                             "trader-in-broker places" % (_p(leg_stop), _p(plan_stop)))
            if stop and not leg_stop:
                warns.append("the stop %s is in the plan only, not on the order: trader-in-broker places the "
                             "stop-loss after the entry fills; set a stop alert too "
                             "(trader-in-alerts: alerts.py add --from-plan)" % _p(stop))
            if not stop:
                if c.get("require_stop", True):
                    later.append("stop: no stop. Every entry needs one (\"require_stop\": true): a "
                                 "stop_loss_trigger_price, from trader-in-exit and trader-in-budget")
                else:
                    warns.append("no stop: the max loss is not capped, so it is not counted in the daily loss")
            elif ref:
                if (long and stop >= ref - CENT) or (not long and stop <= ref + CENT):
                    later.append("stop: the stop %s must be %s the entry %s for a %s"
                                 % (_p(stop), "below" if long else "above", _p(ref), "buy" if long else "short sale"))
                else:
                    risk_c = int(round(abs(ref - stop) * 100))
                    risk_ps = risk_c / 100.0
                    shares = q if q is not None else 0
                    max_loss = round(shares * risk_ps, 2)
                    cap = _f(c.get("max_loss_per_trade_inr"))
                    if cap and max_loss > cap + CENT:
                        later.append("loss: %s shares x %s risk a share = %s at the stop, over your %s max loss "
                                     "per trade" % (_num(shares), _p(risk_ps), money(max_loss), money(cap)))
                    min_rr, min_net = _f(c.get("min_reward_risk")), _f(c.get("min_net_reward_risk"))
                    costs_stop = None
                    if shares:
                        b, s_ = (ref, stop) if long else (stop, ref)
                        costs_stop = trade_costs(b, s_, shares, c.get("costs"), exch)
                        loss_costs = round(max_loss + costs_stop["total"], 2)
                        if cap and max_loss <= cap + CENT and loss_costs > cap + CENT:
                            warns.append("with costs (%s) the loss at the stop is %s, over your %s max loss"
                                         % (money(costs_stop["total"]), money(loss_costs), money(cap)))
                    if target:
                        if (long and target <= ref + CENT) or (not long and target >= ref - CENT):
                            later.append("target: the target %s must be %s the entry %s"
                                         % (_p(target), "above" if long else "below", _p(ref)))
                        else:
                            rr = round(int(round(abs(target - ref) * 100)) / float(risk_c), 2)
                            if min_rr and rr < min_rr - 1e-9:
                                later.append("reward:risk: %.2f (target %s, entry %s, stop %s) is under your "
                                             "minimum %s" % (rr, _p(target), _p(ref), _p(stop), _num(min_rr)))
                            if shares:
                                b, s_ = (ref, target) if long else (target, ref)
                                costs_t = trade_costs(b, s_, shares, c.get("costs"), exch)
                                profit_net = shares * abs(target - ref) - costs_t["total"]
                                net_rr = round(profit_net / loss_costs, 2) if loss_costs else None
                                if min_net and net_rr is not None and net_rr < min_net - 1e-9:
                                    later.append("net r:r: %.2f after costs (%s at the target after %s of costs, "
                                                 "%s at the stop with costs) is under your minimum %s"
                                                 % (net_rr, money(profit_net), money(costs_t["total"]),
                                                    money(loss_costs), _num(min_net)))
                    elif min_rr:
                        later.append("reward:risk: no target to measure it against (min_reward_risk %s)"
                                     % _num(min_rr))
            # circuit band
            band = next((b for b in (_f(o.get("price_band_pct")), _f(plan.get("price_band_pct")),
                                  _f(c.get("price_band_pct"))) if b), None)
            prev = _f(plan.get("prev_close", o.get("prev_close"))) or prev_closes.get(sym)
            if band and prev and ref:
                lo, up = band_limits(prev, band)
                prox = float(c.get("band_proximity_pct") or 1.0) / 100.0
                info.append("circuit band +-%s%% on a previous close of %s: %s to %s"
                            % (_num(band), _p(prev), _p(lo), _p(up)))
                for label, px in (("entry", ref), ("target", target)):
                    if not px:
                        continue
                    if px >= up * (1 - prox) or px <= lo * (1 + prox):
                        later.append("circuit: the %s %s is within %s%% of (or beyond) the %s circuit limit "
                                     "%s: the stock can freeze there and your order may not fill"
                                     % (label, _p(px), _num(prox * 100), "upper" if px > prev else "lower",
                                        _p(up if px > prev else lo)))
            else:
                info.append("circuit band unchecked: no price_band_pct or previous close known "
                            "(add \"price_band_pct\" to the config and a prev_close to the plan or prices.json)")
            daily = _f(c.get("max_daily_loss_inr"))
            if daily and max_loss is not None:
                used = loss_today + batch_loss
                if used + max_loss > daily + CENT:
                    later.append("daily loss: %s already at risk today plus %s for this one = %s, over your %s "
                                 "daily loss limit" % (money(used), money(max_loss), money(used + max_loss),
                                                       money(daily)))
            cap_t = int(c.get("max_trades_per_day") or 0)
            if cap_t and len(entries_today) + batch_entries >= cap_t:
                later.append("trades: %d entries placed today plus %d passed earlier in this batch, your limit "
                             "is %d a day" % (len(entries_today), batch_entries, cap_t))
            later.extend(win_reasons)
            if stop and ref and risk_ps:
                info.append("entry %s (%s), stop %s, target %s: risk %s a share"
                            % (_p(ref), REF_WORDS.get(ref_from, ref_from), _p(stop),
                               _p(target) if target else "none", _p(risk_ps)))
                info.append("max loss %s gross%s%s, reward:risk %s%s%s"
                            % (money(max_loss),
                               (", %s with costs" % money(loss_costs)) if loss_costs is not None else "",
                               (" (limit %s)" % money(c["max_loss_per_trade_inr"]))
                               if _f(c.get("max_loss_per_trade_inr")) else "",
                               ("%.2f" % rr) if rr is not None else "n/a",
                               (" (min %s)" % _num(c["min_reward_risk"])) if _f(c.get("min_reward_risk")) else "",
                               (", %.2f after costs" % net_rr) if net_rr is not None else ""))
            if daily or cap_t:
                info.append("today before this: %d of %s trades, %s of %s daily loss"
                            % (len(entries_today) + batch_entries, cap_t or "unlimited",
                               money(loss_today + batch_loss), money(daily) if daily else "no limit on"))

        # duplicates and the daily order limit
        key = (sym, sidel)
        if key in seen:
            later.append("duplicate: a second %s %s in this batch" % (sidel, sym))
        if key in placed_keys:
            later.append("duplicate: a %s %s was already placed today" % (sidel, sym))
        passed_so_far = sum(1 for r in results if r["verdict"] == "PASS")
        cap_n = int(c.get("max_orders_per_day") or 0)
        if cap_n and count_today + passed_so_far >= cap_n:
            later.append("daily limit: %d placed today plus %d passed earlier in this batch, "
                         "your limit is %d a day" % (count_today, passed_so_far, cap_n))
        seen.add(key)

        if kind == "entry":
            reasons.extend(later)
        else:
            warns.extend("exit, not blocked: " + x for x in later)

        verdict = "BLOCK" if reasons else "PASS"
        if verdict == "PASS":
            if kind == "entry" and side in ("BUY", "SELL"):
                batch_entries += 1
                batch_loss += max_loss or 0.0
            if q is not None and value is not None:
                if side == "BUY":
                    acct["cash"] -= value
                    acct["values"][sym] = acct["values"].get(sym, 0.0) + value
                    acct["shares"][sym] = held + q
                elif side == "SELL":
                    acct["cash"] += value
                    acct["values"][sym] = max(acct["values"].get(sym, 0.0) - value, 0.0)
                    acct["shares"][sym] = held - q
        results.append({
            "index": i, "symbol": sym, "side": sidel, "kind": kind,
            "amount": "%s shares" % (qty,),
            "value_inr": round(value, 2) if value is not None else None,
            "entry_ref": round(ref, 2) if ref else None, "entry_ref_from": ref_from,
            "stop": stop, "target": target, "risk_per_share": risk_ps, "max_loss": max_loss,
            "max_loss_incl_costs": loss_costs, "reward_risk": rr, "net_reward_risk": net_rr,
            "fingerprint": fingerprint(o), "verdict": verdict,
            "reasons": reasons, "warnings": warns, "info": info,
        })

    return {
        "date": today,
        "now_ist": now_ist.strftime("%Y-%m-%d %H:%M"),
        "paper": bool(c.get("paper", True)),
        "results": results,
        "pass": sum(1 for r in results if r["verdict"] == "PASS"),
        "block": sum(1 for r in results if r["verdict"] == "BLOCK"),
        "warnings": top_warn,
        "cash_after": round(acct["cash"], 2),
        "today": {"orders_placed": count_today, "entries_placed": len(entries_today),
                  "loss_at_risk": round(loss_today, 2)},
    }


def _pct(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.2f" % x)


def _num(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.4f" % x).rstrip("0")


def report(res):
    lines = []
    for w in res["warnings"]:
        lines.append("WARNING: " + w)
    if res["warnings"]:
        lines.append("")
    for r in res["results"]:
        lines.append("%-5s #%d %s %s %s, %s" % (r["verdict"], r["index"], r["side"], r["symbol"], r["amount"],
                                                r["kind"]))
        for x in r.get("info", []):
            lines.append("          " + x)
        for x in r["reasons"]:
            lines.append("        - " + x)
        for x in r["warnings"]:
            lines.append("        ~ " + x)
    lines.append("")
    lines.append("%d passed, %d blocked at %s IST. Cash after the passed orders: %s (%s account)."
                 % (res["pass"], res["block"], res["now_ist"], money(res["cash_after"]),
                    "paper" if res["paper"] else "LIVE"))
    if res["block"]:
        lines.append("Blocked orders do not go to the broker. Fix the order or your rules, then check again.")
    else:
        lines.append("Every order passed. trader-in-broker still asks you yes or no for each one.")
    lines.append("Education and tooling, not financial advice.")
    return "\n".join(lines)


def load_prices(pdoc):
    """prices.json -> ({SYM: price}, {SYM: price time as naive UTC or None}, {SYM: previous close}).

    The price time is the quote's own time (detail.time), else when it was fetched
    (detail.fetched), else the file's as_of."""
    if not isinstance(pdoc, dict):
        return {}, {}, {}
    prices = pdoc.get("prices", pdoc)
    if not isinstance(prices, dict):
        return {}, {}, {}
    out, times, prevs = {}, {}, {}
    as_of = parse_utc(pdoc.get("as_of"))
    detail = pdoc.get("detail") or {}
    for s, p in prices.items():
        if _f(p) is None:
            continue
        s = str(s).upper()
        out[s] = float(p)
        d = detail.get(s) or {}
        times[s] = parse_utc(d.get("time")) or parse_utc(d.get("fetched")) or as_of
        if _f(d.get("prev_close")):
            prevs[s] = float(d["prev_close"])
    return out, times, prevs


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check proposed orders against your limits (trader-in-risk).")
    ap.add_argument("--orders", default="trader-in/orders.json")
    ap.add_argument("--config", default="trader-in/config.json")
    ap.add_argument("--portfolio", default="trader-in/portfolio.json",
                    help="your account; if missing, a fresh account funded with the budget")
    ap.add_argument("--prices", default="trader-in/prices.json")
    ap.add_argument("--state", default="trader-in/state/broker.json", help="what trader-in-broker placed today")
    ap.add_argument("--holidays", default="trader-in/holidays.json", help="optional extra NSE holidays")
    ap.add_argument("--now", help="pretend it is this IST time, e.g. \"2026-10-19 10:15\"")
    ap.add_argument("--today", help="YYYY-MM-DD (default: today in IST)")
    ap.add_argument("--out", default="trader-in/state/risk.json", help="where the verdicts are recorded")
    ap.add_argument("--no-write", action="store_true", help="do not record the verdicts")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        now = parse_now(a.now)
        if a.today and not re.match(r"^\d{4}-\d{2}-\d{2}$", a.today):
            raise RiskError("--today wants a date like 2026-10-19")
        doc = read_json(a.orders, "orders file (run trader-in-budget first)")
        orders = doc.get("orders", doc) if isinstance(doc, dict) else doc
        if not isinstance(orders, list) or not orders:
            raise RiskError("no orders in %s" % a.orders)
        cfg = read_json(a.config, "config", required=False) or {}
        portfolio = read_json(a.portfolio, "portfolio", required=False)
        pdoc = read_json(a.prices, "prices", required=False) or {}
        prices, times, prevs = load_prices(pdoc)
        state = read_json(a.state, "broker state", required=False)
        res = check(orders, cfg, portfolio, prices, state, a.today, now, times, load_holidays(a.holidays), prevs)
        if pdoc.get("as_of"):
            res["prices_as_of"] = pdoc["as_of"]
        if not a.no_write:
            d = os.path.dirname(a.out)
            if d:
                os.makedirs(d, exist_ok=True)
            rec = dict(res)
            rec["checked_at"] = datetime.datetime.now(datetime.timezone.utc).replace(
                microsecond=0, tzinfo=None).strftime("%Y-%m-%dT%H:%M:%SZ")
            rec["orders_file"] = a.orders
            tmp = a.out + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(rec, fh, indent=2)
                fh.write("\n")
            os.replace(tmp, a.out)
    except RiskError as e:
        print("check.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(res, indent=2) if a.json else report(res))
    return 1 if res["block"] else 0


if __name__ == "__main__":
    sys.exit(main())
