#!/usr/bin/env python3
"""Order tickets and the decision log for trader-in-broker. Standard library only.

This tool never talks to a broker and never places anything. It does its
work around the one moment that matters, your yes:

  show      renders each proposed order as a plain-English ticket plus the
            exact arguments Claude will send to the broker connector's order
            tool (Zerodha Kite MCP place_order by default, or Dhan). An order
            with a stop and a target shows the two exit orders that follow
            the entry (Kite has no bracket orders) and the max loss at the
            stop. An order is READY only if trader-in-risk passed THIS exact
            order today (matched by fingerprint) and nobody has decided on it.
  approve   records your explicit yes for ONE order, with your reply word for
            word. It refuses "yes to all", "sure", "ok", a yes that names a
            different stock or amount, and any order that is not READY.
  decline   records a no.
  result    records what happened after the Allow once / Deny card:
            placed (with the broker's order id), denied, or failed.
  fill      records a fill in trader-in/portfolio.json (cash and shares).
  flatten   builds an order that closes a symbol's open intraday position by
            flat_by (15:10 IST). It still goes through trader-in-risk and
            your yes.
  log       prints today's decisions.

    python3 ticket.py show                    # every order, READY or not
    python3 ticket.py show --index 1 --json   # one ticket as JSON
    python3 ticket.py approve --index 1 --reply "yes"
    python3 ticket.py result --index 1 --status placed --broker-id 2509...
    python3 ticket.py fill --symbol RELIANCE --side buy --qty 8 --price 2913.45
    python3 ticket.py flatten --symbol RELIANCE --qty 8
    python3 ticket.py log

Paper mode: Kite has no paper account. With "paper": true (the default) a
ticket can be marked READY and approved, but Claude must NOT call the order
tool (a dry run); only "paper": false plus your yes for that exact order leads
to a live call. See SKILL.md.

Everything is written to trader-in/state/broker.json (append only). Dates and
times are IST (UTC+5:30, no DST); --now "2026-10-19 10:15" pins the clock.
Cost rates are as of 2026; check your broker's contract note.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import sys

# The fields of an order that identify it. Same list as trader-in-risk/check.py.
ORDER_FIELDS = ("exchange", "tradingsymbol", "transaction_type", "quantity", "order_type", "product",
                "validity", "variety", "price", "trigger_price")
VALIDITY_WORDS = {"DAY": "good for today", "IOC": "immediate or cancel", "TTL": "time-limited"}
PRODUCT_WORDS = {"MIS": "MIS intraday", "CNC": "CNC delivery", "NRML": "NRML"}
YES_WORDS = ("yes", "y")
BATCH_WORDS = {"all", "every", "everything", "rest", "remaining", "them", "both", "batch", "each"}
DOUBT_WORDS = {"no", "not", "dont", "don't", "wait", "cancel", "stop", "but", "maybe", "later",
               "hold", "unless", "if"}
BROKER_NAMES = {"zerodha": "Zerodha Kite", "dhan": "Dhan", "upstox": "Upstox", "angelone": "Angel One"}
TOOL_NAMES = {"zerodha": "place_order", "dhan": "place_order"}   # verify against the connector's tool list
DEFAULT_FLAT_BY = "15:10"
IST = datetime.timedelta(hours=5, minutes=30)

COST_DEFAULTS = {"brokerage_flat": 20.0, "brokerage_pct": 0.03, "stt_sell_pct": 0.025, "txn_pct": 0.00297,
                 "sebi_pct": 0.0001, "gst_pct": 18.0, "stamp_buy_pct": 0.003, "sl_limit_buffer_pct": 0.3}


class TicketError(Exception):
    pass


# ---------------------------------------------------------------- time (IST, fixed offset)

def to_ist(utc):
    """naive UTC -> naive IST."""
    return utc.replace(tzinfo=None) + IST


def ist_to_utc(local):
    return local - IST


def ts_to_ist(ts):
    return to_ist(datetime.datetime.utcfromtimestamp(ts))


def parse_now(text):
    """ISO time -> naive UTC. A time without an offset is taken as IST."""
    if not text:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise TicketError("--now wants a time like \"2026-10-19 10:15\" (IST) or ...Z (UTC)")
    if dt.tzinfo is None:
        return ist_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def ist_iso(now_utc):
    """naive UTC -> "2026-10-19T10:15:00+05:30" (IST wall clock with its offset)."""
    return to_ist(now_utc).replace(microsecond=0).isoformat() + "+05:30"


# ---------------------------------------------------------------- files

def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise TicketError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise TicketError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def rec_day(rec):
    """The trading day a decision belongs to: its "date" (the day it was made under), else the day of "at"."""
    return str(rec.get("date") or str(rec.get("at", ""))[:10])


# ---------------------------------------------------------------- numbers, rupees, ticks

def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _str_num(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        f = float(v)
        return str(int(f)) if f == int(f) else repr(f)
    return str(v)


def indian_group(int_part):
    """'1234567' -> '12,34,567' (last three digits, then pairs)."""
    s = str(int_part)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    pairs = []
    while len(head) > 2:
        pairs.insert(0, head[-2:])
        head = head[:-2]
    if head:
        pairs.insert(0, head)
    return ",".join(pairs + [tail])


def inr(v, drop00=True):
    """12345.5 -> 'Rs 12,345.50'; whole rupees drop the .00 (Rs 1,250)."""
    f = float(v)
    neg = f < 0
    s = "%.2f" % abs(f)
    whole, frac = s.split(".")
    out = "Rs " + indian_group(whole) + ("" if drop00 and frac == "00" else "." + frac)
    return "-" + out if neg else out


def _p(v):
    return "%.2f" % float(v)


def tick_round(price, how="nearest", tick=0.05):
    """Round to the NSE tick (Rs 0.05) using integer paise. how: nearest, down, up."""
    paise = int(round(float(price) * 100))
    t = int(round(tick * 100))
    q, r = divmod(paise, t)
    if how == "down" or (how == "nearest" and r * 2 < t):
        n = q
    else:
        n = q + (1 if r else 0)
    return round(n * t / 100.0, 2)


def on_tick(price, tick=0.05):
    paise = int(round(float(price) * 100))
    return abs(float(price) * 100 - paise) < 1e-6 and paise % int(round(tick * 100)) == 0


# ---------------------------------------------------------------- costs (intraday equity, NSE, rates as of 2026)

def trade_costs(buy_value, sell_value, cfg=None):
    """Round-trip intraday costs: brokerage (min of flat and pct, per executed order), STT on the sell side,
    NSE transaction charge, SEBI fee, 18% GST on (brokerage + transaction + SEBI), stamp duty on the buy side.
    Rates come from cfg with the defaults above; check your broker's contract note."""
    c = dict(COST_DEFAULTS)
    c.update({k: v for k, v in (cfg or {}).items() if k in COST_DEFAULTS and v is not None})
    brokerage = sum(min(c["brokerage_flat"], v * c["brokerage_pct"] / 100.0) for v in (buy_value, sell_value) if v > 0)
    stt = sell_value * c["stt_sell_pct"] / 100.0
    txn = (buy_value + sell_value) * c["txn_pct"] / 100.0
    sebi = (buy_value + sell_value) * c["sebi_pct"] / 100.0
    gst = (brokerage + txn + sebi) * c["gst_pct"] / 100.0
    stamp = buy_value * c["stamp_buy_pct"] / 100.0
    parts = {"brokerage": brokerage, "stt": stt, "transaction": txn, "sebi": sebi, "gst": gst, "stamp": stamp}
    parts = {k: round(v, 2) for k, v in parts.items()}
    parts["total"] = round(sum(parts.values()), 2)
    return parts


# ---------------------------------------------------------------- the order

def fingerprint(order):
    """Same function as trader-in-risk/check.py: identifies the exact order."""
    core = {k: order[k] for k in ORDER_FIELDS if k in order and order[k] is not None}
    blob = json.dumps(core, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _int(v):
    f = _f(v)
    return int(round(f)) if f is not None else v


def _num(v):
    f = _f(v)
    return round(f, 2) if f is not None else v


def side_of(order):
    return str(order.get("transaction_type", "")).upper()


def stop_target(order):
    plan = order.get("plan") or {}
    stop = _f(order.get("stop", plan.get("stop")))
    target = _f(order.get("target", plan.get("target")))
    return stop, target


def exit_legs(order, cfg=None):
    """The two exit orders that follow an entry fill, as Kite orders: a stop-loss (SL, trigger + limit a
    small buffer beyond it so it still fills) and a LIMIT target. Empty list if the order has no stop/target.
    Regular orders are not OCO: when one leg fills, the user must cancel the other."""
    stop, target = stop_target(order)
    if stop is None and target is None:
        return []
    buf = float((cfg or {}).get("sl_limit_buffer_pct", COST_DEFAULTS["sl_limit_buffer_pct"])) / 100.0
    side = side_of(order)
    opp = "SELL" if side == "BUY" else "BUY"
    base = {"variety": "regular", "exchange": order.get("exchange", "NSE"),
            "tradingsymbol": order.get("tradingsymbol"), "transaction_type": opp,
            "quantity": _int(order.get("quantity")), "product": order.get("product", "MIS"), "validity": "DAY"}
    legs = []
    if stop is not None:
        trig = tick_round(stop)
        limit = tick_round(trig * (1 - buf), "down") if opp == "SELL" else tick_round(trig * (1 + buf), "up")
        legs.append(dict(base, order_type="SL", trigger_price=trig, price=limit))
    if target is not None:
        legs.append(dict(base, order_type="LIMIT", price=tick_round(target)))
    return legs


def tool_input(order, broker="zerodha"):
    """The exact arguments for the connector's order tool. Kite names by default (numbers as numbers;
    match the types in the connector's own tool listing). "why", "plan", "stop", "target" are ours and
    are never sent. A tag (max 20 letters/digits) is added so the order can be found at the broker."""
    if str(broker).lower() == "dhan":
        return dhan_input(order)
    out = {"variety": order.get("variety", "regular"), "exchange": order.get("exchange", "NSE")}
    for k in ("tradingsymbol", "transaction_type", "quantity", "product", "order_type", "validity",
              "price", "trigger_price"):
        v = order.get(k)
        if v is None:
            v = {"product": "MIS", "order_type": "LIMIT" if order.get("price") is not None else "MARKET",
                 "validity": "DAY"}.get(k)
        if v is None:
            continue
        out[k] = _int(v) if k == "quantity" else _num(v) if k in ("price", "trigger_price") else str(v).upper() \
            if k in ("transaction_type", "product", "order_type", "validity") else v
    out["tag"] = str(order.get("tag") or ("tin" + fingerprint(order)))[:20]
    return out


def dhan_input(order):
    """Dhan's order fields (DhanHQ naming). Dhan needs its numeric securityId from its instrument list:
    put it in the order as "security_id"; otherwise the placeholder tells Claude to look it up."""
    ot = {"MARKET": "MARKET", "LIMIT": "LIMIT", "SL": "STOP_LOSS", "SL-M": "STOP_LOSS_MARKET"}
    seg = {"NSE": "NSE_EQ", "BSE": "BSE_EQ"}
    typ = str(order.get("order_type") or ("LIMIT" if order.get("price") is not None else "MARKET")).upper()
    prod = str(order.get("product", "MIS")).upper()
    out = {"securityId": str(order.get("security_id") or "LOOK UP securityId for %s from Dhan's instrument list"
                             % order.get("tradingsymbol")),
           "exchangeSegment": seg.get(str(order.get("exchange", "NSE")).upper(), "NSE_EQ"),
           "transactionType": side_of(order), "quantity": _int(order.get("quantity")),
           "orderType": ot.get(typ, typ), "productType": "INTRADAY" if prod == "MIS" else "CNC" if prod == "CNC" else prod,
           "validity": str(order.get("validity", "DAY")).upper()}
    if order.get("price") is not None:
        out["price"] = _num(order["price"])
    if order.get("trigger_price") is not None:
        out["triggerPrice"] = _num(order["trigger_price"])
    out["correlationId"] = ("tin" + fingerprint(order))[:20]
    return out


def max_loss(order, cfg=None):
    """(rupees, stop) lost if the stop fills exactly at the stop, or (None, stop). Gross: no costs."""
    stop, _t = stop_target(order)
    q = _f(order.get("quantity"))
    if not stop or not q:
        return None, stop
    plan = order.get("plan") or {}
    if str(order.get("order_type", "")).upper() == "LIMIT" and _f(order.get("price")):
        entry = _f(order["price"])
    elif _f(plan.get("max_loss")) is not None:
        return round(_f(plan["max_loss"]), 2), stop
    else:
        entry = _f(plan.get("entry"))
    if not entry:
        return None, stop
    risk = abs(entry - stop)
    return round(q * int(round(risk * 100)) / 100.0, 2), stop


def stop_costs(order, cfg=None):
    """Round-trip costs if the entry fills at its price and the stop fills at the stop, or None."""
    stop, _t = stop_target(order)
    q = _f(order.get("quantity"))
    plan = order.get("plan") or {}
    entry = _f(order.get("price")) or _f(plan.get("entry"))
    if not (stop and q and entry):
        return None
    side = side_of(order)
    buy, sell = (entry, stop) if side == "BUY" else (stop, entry)
    return trade_costs(buy * q, sell * q, cfg)


def plain_parts(order, cfg=None):
    """The ticket in plain words, one part per line."""
    side = side_of(order)
    sym = order.get("tradingsymbol", "?")
    typ = str(order.get("order_type") or ("LIMIT" if order.get("price") is not None else "MARKET")).upper()
    prod = PRODUCT_WORDS.get(str(order.get("product", "MIS")).upper(), order.get("product"))
    val = VALIDITY_WORDS.get(str(order.get("validity", "DAY")).upper(), order.get("validity"))
    q = _str_num(_int(order.get("quantity")))
    if typ == "LIMIT":
        how = "limit %s" % inr(order.get("price"))
    elif typ == "SL":
        how = "stop-loss, trigger %s, limit %s" % (inr(order.get("trigger_price")), inr(order.get("price")))
    elif typ == "SL-M":
        how = "stop-loss market, trigger %s" % inr(order.get("trigger_price"))
    else:
        how = "market"
    parts = ["%s %s %s (%s), %s, %s, %s" % (side, q, sym, order.get("exchange", "NSE"), how, prod, val)]
    stop, target = stop_target(order)
    legs = exit_legs(order, cfg)
    for leg in legs:
        if leg["order_type"] == "SL":
            parts.append("then, once it fills: %s %s SL stop-loss, trigger %s, limit %s" % (
                leg["transaction_type"], q, inr(leg["trigger_price"]), inr(leg["price"])))
        else:
            parts.append("and: %s %s LIMIT target %s" % (leg["transaction_type"], q, inr(leg["price"])))
    if legs:
        parts.append("these are separate orders, not OCO: when one fills, cancel the other yourself")
    loss, st = max_loss(order, cfg)
    if loss is not None:
        c = stop_costs(order, cfg)
        extra = ""
        if c:
            extra = "; about %s with costs (%s)" % (inr(loss + c["total"]), "costs " + inr(c["total"]))
        parts.append("max loss about %s gross if the stop fills at %s%s (it can fill worse in a fast market)"
                     % (inr(loss), _p(st), extra))
    return parts


def plain(order, cfg=None):
    """BUY 8 RELIANCE (NSE), limit Rs 2,913.45, MIS intraday, good for today / then, once it fills: ..."""
    return " / ".join(plain_parts(order, cfg))


def order_warnings(order):
    """Plain checks the ticket can make without any data."""
    w = []
    q = _f(order.get("quantity"))
    if q is None or q <= 0 or q != int(q):
        w.append("quantity must be a whole number of shares")
    for k in ("price", "trigger_price"):
        v = _f(order.get(k))
        if v is not None and not on_tick(v):
            w.append("%s %s is not a multiple of the Rs 0.05 tick; the exchange rejects it" % (k, _p(v)))
    prod = str(order.get("product", "MIS")).upper()
    if prod != "MIS":
        w.append("product %s: this pack trades intraday (MIS) only" % prod)
    if str(order.get("variety", "regular")).lower() in ("co", "bo", "iceberg"):
        w.append("variety %s: Kite bracket orders are discontinued; use regular orders" % order.get("variety"))
    return w


def amount_numbers(order, cfg=None):
    nums = []
    for k in ("quantity", "price", "trigger_price", "stop", "target"):
        if order.get(k) is not None:
            v = _f(order[k])
            if v is not None:
                nums.append(v)
    for k in ("stop", "target", "entry"):
        v = _f((order.get("plan") or {}).get(k))
        if v is not None and k != "entry":
            nums.append(v)
    for leg in exit_legs(order, cfg):
        for k in ("price", "trigger_price"):
            if leg.get(k) is not None:
                nums.append(float(leg[k]))
    loss, _ = max_loss(order, cfg)
    if loss is not None:
        nums.append(loss)
    return nums


def parse_yes(reply, order, batch_symbols=(), cfg=None):
    """Is this reply an explicit yes for THIS one order? Returns (ok, why)."""
    raw = (reply or "").strip()
    if not raw:
        return False, "the reply is empty"
    if "?" in raw:
        return False, "the reply is a question, not a yes"
    words = re.findall(r"[a-z']+", raw.lower())
    if not words or words[0] not in YES_WORDS:
        return False, "only a reply that starts with \"yes\" counts (not ok, sure, go, do it)"
    if BATCH_WORDS & set(words):
        return False, "a yes covers one order at a time, not a batch"
    if DOUBT_WORDS & set(words[1:]):
        return False, "the reply has a condition or a doubt in it; ask again"
    sym = str(order.get("tradingsymbol", "")).upper()
    tokens = set(re.findall(r"[A-Z][A-Z0-9&\-]{0,19}", raw.upper()))
    others = {s.upper() for s in batch_symbols} - {sym}
    named = tokens & others
    if named:
        return False, "the reply names %s, but this order is for %s" % (", ".join(sorted(named)), sym)
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", raw)]
    if nums:
        want = amount_numbers(order, cfg)
        if not any(abs(n - w) < 0.005 for n in nums for w in want):
            return False, "the reply says %s, but this order is %s" % (
                ", ".join(_str_num(n) for n in nums), plain(order, cfg))
    return True, "explicit yes for %s" % plain(order, cfg)


# ---------------------------------------------------------------- state

def load_state(path):
    return read_json(path, "broker state", required=False) or {"orders": []}


def latest(state, fp, today):
    """The latest decision recorded today for this fingerprint, or None."""
    found = None
    for rec in state.get("orders", []):
        if rec.get("fingerprint") == fp and rec_day(rec) == today:
            found = rec
    return found


def risk_verdict(risk, fp, today):
    if not risk:
        return None, "trader-in-risk has not checked these orders (run check.py)"
    if risk.get("date") != today:
        return None, "the risk check is from %s, not today; run check.py again" % risk.get("date")
    for r in risk.get("results", []):
        if r.get("fingerprint") == fp:
            return r, None
    return None, "this exact order was not in the last risk check (it changed or is new); run check.py again"


def broker_of(cfg):
    return str(cfg.get("broker", "zerodha")).lower()


def tool_of(cfg):
    return TOOL_NAMES.get(broker_of(cfg), "the connector's order tool")


def status_of(order, risk, state, today, cfg=None):
    """(ready, label, risk_result)"""
    fp = fingerprint(order)
    rv, why = risk_verdict(risk, fp, today)
    if rv is None:
        return False, "NOT READY: " + why, None
    if rv.get("verdict") != "PASS":
        return False, "BLOCKED by trader-in-risk: " + "; ".join(rv.get("reasons", [])), rv
    rec = latest(state, fp, today)
    if rec:
        st = rec.get("status")
        if st == "approved":
            return False, "APPROVED by you at %s, waiting for the order-tool call" % rec.get("at"), rv
        return False, "DONE: %s at %s" % (st, rec.get("at")), rv
    return True, "READY: trader-in-risk PASS, waiting for your yes", rv


def kind_of(order, rv):
    """entry or exit, as trader-in-risk saw it (older checks: a buy is an entry)."""
    if rv and rv.get("kind"):
        return rv["kind"]
    return "entry" if side_of(order) == "BUY" else "exit"


# ---------------------------------------------------------------- rendering

def render(order, idx, total, cfg, risk, state, today):
    ready, label, rv = status_of(order, risk, state, today, cfg)
    broker = broker_of(cfg)
    paper = cfg.get("paper", True)
    acct = "PAPER / DRY RUN, nothing will be sent" if paper else "LIVE ACCOUNT, REAL MONEY"
    lines = ["ORDER %d of %d, %s, %s" % (idx, total, acct, BROKER_NAMES.get(broker, broker))]
    for part in plain_parts(order, cfg):
        lines.append("  " + part)
    if order.get("why"):
        lines.append("  why: " + order["why"])
    lines.append("  " + label)
    for w in (rv or {}).get("warnings", []):
        lines.append("  note: " + w)
    for w in order_warnings(order):
        lines.append("  check: " + w)
    if paper:
        lines.append("  Kite has no paper account: in paper mode this ticket is a dry run and Claude does not")
        lines.append("  call the order tool. It would call %s with exactly:" % tool_of(cfg))
    else:
        lines.append("  Claude will call %s with exactly:" % tool_of(cfg))
    for l in json.dumps(tool_input(order, broker), indent=2).splitlines():
        lines.append("    " + l)
    legs = exit_legs(order, cfg)
    if legs:
        lines.append("  After the entry fills (not before), the exit orders are:")
        for leg in legs:
            lines.append("    " + json.dumps(tool_input(leg, broker)))
        lines.append("  Each exit leg needs its own risk check and your yes. Regular orders are not OCO.")
    if ready:
        lines.append("  Reply \"yes\" to approve this one order, or \"no\" to skip it.")
        if not paper:
            lines.append("  Claude's own card then asks again: Allow once places it, Deny stops it.")
    return "\n".join(lines), ready


def ticket_json(order, idx, cfg, risk, state, today):
    ready, label, rv = status_of(order, risk, state, today, cfg)
    loss, stop = max_loss(order, cfg)
    broker = broker_of(cfg)
    return {"index": idx, "ready": ready, "status": label, "plain": plain(order, cfg),
            "fingerprint": fingerprint(order), "paper": bool(cfg.get("paper", True)),
            "broker": broker, "tool": tool_of(cfg), "tool_input": tool_input(order, broker),
            "exit_legs": [tool_input(l, broker) for l in exit_legs(order, cfg)],
            "why": order.get("why", ""), "max_loss": loss, "stop": stop,
            "warnings": order_warnings(order)}


# ---------------------------------------------------------------- fills -> portfolio

def apply_fill(portfolio_path, cfg, symbol, side, qty, price, date):
    """Record a filled order in trader-in/portfolio.json: cash and shares, with a
    cost-basis lot per buy (oldest lots are relieved first on a sell). Long-only ledger."""
    pf = read_json(portfolio_path, "portfolio", required=False)
    if pf is None:
        budget = cfg.get("budget")
        if not budget:
            raise TicketError("no %s yet and no budget in the config to start it from" % portfolio_path)
        pf = {"cash": float(budget), "positions": []}
    symbol = symbol.upper()
    qty, price = float(qty), float(price)
    if qty <= 0 or price <= 0:
        raise TicketError("a fill needs a positive qty and price")
    cost = round(qty * price, 2)
    pos = None
    for p in pf.setdefault("positions", []):
        if str(p.get("ticker", "")).upper() == symbol:
            pos = p
    if side == "buy":
        if pos is None:
            pos = {"ticker": symbol, "shares": 0.0, "lots": []}
            pf["positions"].append(pos)
        lots = pos.setdefault("lots", [])
        lots.append({"id": "%s-%d" % (symbol, len(lots) + 1), "date": date, "shares": qty, "cost": cost})
        pos["shares"] = round(float(pos.get("shares", 0)) + qty, 6)
        pf["cash"] = round(float(pf.get("cash", 0)) - cost, 2)
    else:
        if pos is None or float(pos.get("shares", 0)) + 1e-9 < qty:
            raise TicketError("cannot record selling %s %s: the portfolio holds %s (this ledger is long-only; "
                              "intraday shorts are not tracked here)"
                              % (_str_num(qty), symbol, pos.get("shares", 0) if pos else 0))
        left = qty
        for lot in sorted(pos.get("lots", []), key=lambda l: l.get("date", "")):
            if left <= 1e-9:
                break
            take = min(left, float(lot["shares"]))
            per = float(lot["cost"]) / float(lot["shares"]) if float(lot["shares"]) else 0
            lot["cost"] = round(float(lot["cost"]) - per * take, 2)
            lot["shares"] = round(float(lot["shares"]) - take, 6)
            left -= take
        pos["lots"] = [l for l in pos.get("lots", []) if float(l["shares"]) > 1e-9]
        pos["shares"] = round(float(pos["shares"]) - qty, 6)
        if pos["shares"] <= 1e-9:
            pf["positions"].remove(pos)
        pf["cash"] = round(float(pf.get("cash", 0)) + cost, 2)
    write_json(portfolio_path, pf)
    return pf


def log_fill(state_path, now, today, symbol, side, qty, price):
    """A fill in the log, so trader-in-risk can count the day's trades."""
    state = load_state(state_path)
    state.setdefault("orders", []).append({
        "at": ist_iso(now), "date": today, "status": "filled", "symbol": symbol.upper(), "side": side,
        "qty": _str_num(float(qty)), "price": float(price),
        "plain": "%s %s %s at %s" % (side.upper(), _str_num(float(qty)), symbol.upper(), _p(price))})
    write_json(state_path, state)


# ---------------------------------------------------------------- commands

def _clock(a):
    now = parse_now(getattr(a, "now", None))
    today = getattr(a, "today", None) or to_ist(now).date().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", today):
        raise TicketError("--today wants a date like 2026-10-19")
    return now, today


def _load(a):
    doc = read_json(a.orders, "orders file (run trader-in-budget, or ticket.py flatten, first)")
    orders = doc.get("orders", doc) if isinstance(doc, dict) else doc
    if not isinstance(orders, list) or not orders:
        raise TicketError("no orders in %s" % a.orders)
    cfg = read_json(a.config, "config", required=False) or {}
    risk = read_json(a.risk, "risk check", required=False)
    state = load_state(a.state)
    now, today = _clock(a)
    return orders, cfg, risk, state, today, now


def _pick(orders, index):
    if index is None:
        raise TicketError("say which order: --index N")
    if not 1 <= index <= len(orders):
        raise TicketError("there is no order %d (there are %d)" % (index, len(orders)))
    return orders[index - 1]


def cmd_show(a):
    orders, cfg, risk, state, today, now = _load(a)
    picks = [(a.index, _pick(orders, a.index))] if a.index else list(enumerate(orders, 1))
    if a.json:
        out = [ticket_json(o, i, cfg, risk, state, today) for i, o in picks]
        print(json.dumps(out[0] if a.index else out, indent=2))
        return 0 if any(t["ready"] for t in out) else 1
    blocks, any_ready = [], False
    for i, o in picks:
        text, ready = render(o, i, len(orders), cfg, risk, state, today)
        blocks.append(text)
        any_ready = any_ready or ready
    print("\n\n".join(blocks))
    print("\nOne order at a time: a yes covers one ticket, never the batch. Education and tooling, "
          "not financial advice.")
    return 0 if any_ready else 1


def cmd_approve(a):
    orders, cfg, risk, state, today, now = _load(a)
    order = _pick(orders, a.index)
    ready, label, rv = status_of(order, risk, state, today, cfg)
    if not ready:
        raise TicketError("order %d is not ready: %s" % (a.index, label))
    ok, why = parse_yes(a.reply, order, [o.get("tradingsymbol", "") for o in orders], cfg)
    if not ok:
        print("Not recorded: %s. Ask the user again with the ticket for order %d." % (why, a.index))
        return 1
    loss, stop = max_loss(order, cfg)
    broker = broker_of(cfg)
    rec = {"at": ist_iso(now), "date": today, "index": a.index, "fingerprint": fingerprint(order),
           "symbol": str(order.get("tradingsymbol", "")).upper(), "side": side_of(order).lower(),
           "qty": order.get("quantity"), "kind": kind_of(order, rv), "max_loss": loss, "stop": stop,
           "plain": plain(order, cfg), "status": "approved", "reply": a.reply,
           "paper": bool(cfg.get("paper", True)), "broker": broker}
    state.setdefault("orders", []).append(rec)
    write_json(a.state, state)
    print("Recorded your yes for order %d: %s." % (a.index, plain(order, cfg)))
    if cfg.get("paper", True):
        print("Paper mode: this is a dry run. Do NOT call the order tool. Show the ticket and record it with: "
              "ticket.py result --index %d --status placed --note \"paper dry run\" (or denied)." % a.index)
        print("It would have sent:")
        print(json.dumps(tool_input(order, broker), indent=2))
    else:
        print("Now call %s with exactly:" % tool_of(cfg))
        print(json.dumps(tool_input(order, broker), indent=2))
        print("Claude's card shows Allow once / Deny. Then: ticket.py result --index %d --status "
              "placed|denied|failed" % a.index)
    return 0


def cmd_decline(a):
    orders, cfg, risk, state, today, now = _load(a)
    order = _pick(orders, a.index)
    rec = {"at": ist_iso(now), "date": today, "index": a.index, "fingerprint": fingerprint(order),
           "symbol": str(order.get("tradingsymbol", "")).upper(), "side": side_of(order).lower(),
           "plain": plain(order, cfg), "status": "declined", "reply": a.reply or "no"}
    state.setdefault("orders", []).append(rec)
    write_json(a.state, state)
    print("Recorded: you said no to order %d (%s). Nothing was sent." % (a.index, plain(order, cfg)))
    return 0


def cmd_result(a):
    orders, cfg, risk, state, today, now = _load(a)
    order = _pick(orders, a.index)
    fp = fingerprint(order)
    rec = latest(state, fp, today)
    if not rec or rec.get("status") != "approved":
        raise TicketError("order %d has no yes recorded today; a result can only follow an approval" % a.index)
    new = {"at": ist_iso(now), "date": today, "index": a.index, "fingerprint": fp, "symbol": rec["symbol"],
           "side": rec["side"], "plain": rec["plain"], "status": a.status}
    for k in ("qty", "kind", "max_loss", "stop"):
        if rec.get(k) is not None:
            new[k] = rec[k]
    if a.broker_id:
        new["broker_order_id"] = a.broker_id
    if a.note:
        new["note"] = a.note
    state["orders"].append(new)
    write_json(a.state, state)
    print("Recorded order %d as %s." % (a.index, a.status))
    if a.status == "placed" and a.filled_qty and a.filled_price:
        apply_fill(a.portfolio, cfg, rec["symbol"], rec["side"], a.filled_qty, a.filled_price, today)
        log_fill(a.state, now, today, rec["symbol"], rec["side"], a.filled_qty, a.filled_price)
        print("Added the fill to %s." % a.portfolio)
    elif a.status == "placed":
        print("When it fills, record it: ticket.py fill --symbol %s --side %s --qty Q --price P"
              % (rec["symbol"], rec["side"]))
        if rec.get("kind") == "entry" and exit_legs(order, cfg):
            print("Then the stop-loss and target are separate orders: each needs risk + your yes. When one "
                  "fills, cancel the other and record that fill the same way.")
    return 0


def cmd_fill(a):
    cfg = read_json(a.config, "config", required=False) or {}
    now = parse_now(a.now)
    date = a.date or to_ist(now).date().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise TicketError("--date wants a date like 2026-10-19")
    pf = apply_fill(a.portfolio, cfg, a.symbol, a.side, a.qty, a.price, date)
    log_fill(a.state, now, date, a.symbol, a.side, a.qty, a.price)
    print("Recorded %s %s %s at %s on %s in %s. Cash now %s." % (a.side, a.qty, a.symbol.upper(),
                                                                inr(a.price), date, a.portfolio,
                                                                inr(pf["cash"])))
    return 0


def cmd_flatten(a):
    cfg = read_json(a.config, "config", required=False) or {}
    sym = a.symbol.strip().upper()
    now, today = _clock(a)
    source = "the broker's positions"
    if a.qty is not None:
        qty = _f(a.qty)
        if qty is None or qty <= 0 or qty != int(qty):
            raise TicketError("--qty wants the whole number of shares you hold, like --qty 8")
    else:
        pf = read_json(a.portfolio, "portfolio", required=False) or {}
        qty = sum(_f(p.get("shares", p.get("qty"))) or 0 for p in pf.get("positions", [])
                  if str(p.get("ticker") or p.get("symbol") or "").upper() == sym)
        source = a.portfolio
        if qty <= 1e-9:
            raise TicketError("nothing to flatten: no %s shares in %s. Check the broker (positions, net "
                              "quantity of %s) and pass --qty if you do hold some" % (sym, a.portfolio, sym))
    plan = read_json(a.plan, "plan", required=False) or {}
    flat_by = (plan.get("flat_by") if str(plan.get("symbol", "")).upper() == sym else None) \
        or cfg.get("flat_by") or DEFAULT_FLAT_BY
    order = {"variety": "regular", "exchange": cfg.get("exchange", "NSE"), "tradingsymbol": sym,
             "transaction_type": a.side.upper(), "quantity": int(qty), "product": "MIS", "validity": "DAY"}
    if a.limit is not None:
        order.update({"order_type": "LIMIT", "price": tick_round(a.limit)})
    else:
        order["order_type"] = "MARKET"
    order["why"] = ("flat by %s IST: closes the %s intraday position before the broker's auto square-off "
                    "(~15:15-15:20) (qty from %s)" % (flat_by, sym, source))
    old = read_json(a.orders, "orders", required=False)
    replaced = len(old.get("orders", [])) if isinstance(old, dict) else 0
    doc = {"created_by": "trader-in-broker", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
           "status": "proposed", "paper": bool(cfg.get("paper", True)),
           "note": "Flatten ticket. Nothing is placed until trader-in-risk passes it and you say yes in the chat.",
           "source": "ticket.py flatten %s on %s" % (sym, today), "orders": [order]}
    write_json(a.orders, doc)
    print("Flatten %s: %s (flat by %s IST)." % (sym, plain(order, cfg), flat_by))
    print("Wrote it to %s%s." % (a.orders, (" (it replaced %d earlier proposal%s)"
                                             % (replaced, "" if replaced == 1 else "s")) if replaced else ""))
    if a.qty is None:
        print("The qty comes from %s. Check it against the broker's positions for %s before you say yes." % (source, sym))
    print("Next:")
    print("  1. trader-in-risk: check.py. An order that only closes what you hold is never blocked by the")
    print("     daily limits or the entry window.")
    print("  2. ticket.py show, then the user's yes for this one order.")
    print("  3. If the stop-loss and target orders are still open, cancel them FIRST with the connector's order")
    print("     list and cancel tools (each cancel needs approval). Otherwise a leg can fill after you close")
    print("     and open a new, unwanted position. Then place this ticket, then ticket.py result.")
    print("  4. Brokers auto square-off MIS around 15:15-15:20 IST and charge for it; do not rely on it.")
    return 0


def cmd_log(a):
    state = load_state(a.state)
    now, today = _clock(a)
    rows = [r for r in state.get("orders", []) if a.all or rec_day(r) == today]
    if not rows:
        print("No decisions recorded%s." % ("" if a.all else " today"))
        return 1
    for r in rows:
        extra = (" id " + r["broker_order_id"]) if r.get("broker_order_id") else ""
        reply = (' reply "%s"' % r["reply"]) if r.get("reply") and r["status"] in ("approved", "declined") else ""
        loss = (" max loss %s" % inr(r["max_loss"])) if r.get("max_loss") is not None and r["status"] == "placed" else ""
        idx = ("#%s" % r["index"]) if r.get("index") is not None else "  "
        print("%s  %s %-9s %s%s%s%s" % (r.get("at"), idx, r.get("status"), r.get("plain"), reply, loss, extra))
    placed = sum(1 for r in rows if r.get("status") == "placed")
    print("%d placed%s." % (placed, "" if a.all else " today"))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Order tickets and your yes (trader-in-broker). Never places orders.")
    sub = ap.add_subparsers(dest="cmd")

    def clock(p):
        p.add_argument("--now", help="pretend it is this IST time, e.g. \"2026-10-19 10:15\"")
        p.add_argument("--today", help="YYYY-MM-DD (default: today in IST)")

    def common(p):
        p.add_argument("--orders", default="trader-in/orders.json")
        p.add_argument("--config", default="trader-in/config.json")
        p.add_argument("--risk", default="trader-in/state/risk.json")
        p.add_argument("--state", default="trader-in/state/broker.json")
        clock(p)

    p = sub.add_parser("show", help="render the tickets")
    common(p)
    p.add_argument("--index", type=int)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("approve", help="record the user's explicit yes for one order")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply", required=True, help="the user's reply, word for word")
    p = sub.add_parser("decline", help="record a no")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply")
    p = sub.add_parser("result", help="record what happened after the Allow once / Deny card")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--status", required=True, choices=["placed", "denied", "failed"])
    p.add_argument("--broker-id")
    p.add_argument("--note")
    p.add_argument("--filled-qty")
    p.add_argument("--filled-price")
    p.add_argument("--portfolio", default="trader-in/portfolio.json")
    p = sub.add_parser("fill", help="record a fill in trader-in/portfolio.json")
    p.add_argument("--symbol", required=True)
    p.add_argument("--side", required=True, choices=["buy", "sell"])
    p.add_argument("--qty", required=True)
    p.add_argument("--price", required=True)
    p.add_argument("--date", help="YYYY-MM-DD (default: today in IST)")
    p.add_argument("--now")
    p.add_argument("--portfolio", default="trader-in/portfolio.json")
    p.add_argument("--config", default="trader-in/config.json")
    p.add_argument("--state", default="trader-in/state/broker.json")
    p = sub.add_parser("flatten", help="an order that closes a symbol's intraday position by flat_by")
    p.add_argument("--symbol", required=True)
    p.add_argument("--qty", help="shares you hold, from the broker's positions (default: trader-in/portfolio.json)")
    p.add_argument("--side", default="sell", choices=["sell", "buy"],
                   help="sell closes a long (default); buy closes an intraday short")
    p.add_argument("--limit", type=float, help="make it a LIMIT order at this price instead of MARKET")
    p.add_argument("--orders", default="trader-in/orders.json", help="where the ticket is written")
    p.add_argument("--portfolio", default="trader-in/portfolio.json")
    p.add_argument("--plan", default="trader-in/plan.json")
    p.add_argument("--config", default="trader-in/config.json")
    clock(p)
    p = sub.add_parser("log", help="today's decisions")
    p.add_argument("--state", default="trader-in/state/broker.json")
    clock(p)
    p.add_argument("--all", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"show": cmd_show, "approve": cmd_approve, "decline": cmd_decline, "result": cmd_result,
                "fill": cmd_fill, "flatten": cmd_flatten, "log": cmd_log}[a.cmd](a)
    except TicketError as e:
        print("ticket.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
