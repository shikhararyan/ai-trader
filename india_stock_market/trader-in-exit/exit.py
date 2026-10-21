#!/usr/bin/env python3
"""Exit Planner for trader-in-exit: sets the stop and the target BEFORE you
enter, so you know when to get out. NSE / BSE intraday (MIS) stocks. Standard
library only. Long side only. It never places an order.

    python3 exit.py plan                                    # from trader-in/entry.json: or-mid stop, 2R target
    python3 exit.py plan --stop or-mid --target 1R --write  # RELIANCE 19 Oct: stop 1,215.35, target 1,240.25
    python3 exit.py plan --symbol RELIANCE --entry 1227.80 --or-high 1223.40 --or-low 1207.30 --qty 8
    python3 exit.py plan --stop atr:1.5 --offline RELIANCE.json   # ATR needs the session's bars
    python3 exit.py plan --symbol TCS --entry 2500 --setup level --stop pct:1
    python3 exit.py show                                    # the current trader-in/plan.json

Stops (a long's stop rounds DOWN to the 0.05 tick, away from the entry):
  or-mid     the opening-range midpoint (the default for an orb entry)
  or-low     the opening-range low
  price:X    your price
  pct:X      X percent under the entry
  atr:K      K times the 14-bar ATR under the entry, on the session's bars up
             to the entry bar (--offline FILE or Yahoo). With fewer than 14
             bars by then it averages all of them and says so.
  A level setup has no opening-range default: give a stop.

Targets (round half up to the 0.05 tick):
  2R (default), 1R, 1.5R ...   entry + R x risk, where risk = entry - stop
  price:X                      your price

Refused, with the reason: a stop at or above the entry, a target at or below
it, a risk under 0.05% of the price (too tight to survive the spread), an
entry.json that has not triggered (unless you give --entry), a short (this
pack plans longs only).

Costs: the plan shows R gross and net of the round-trip intraday costs of
the NSE cash segment (brokerage, STT on the sell side, exchange charge, SEBI
fee, 18% GST, stamp duty on the buy side). The rates are in the config with
the defaults below, as of 2026: check your broker's contract note. Costs
depend on the quantity (the brokerage is capped at a flat Rs 20 an order), so
give --qty N, or set "max_loss_per_trade_inr" in the config (qty = max loss
over the risk a share). With neither, a reference size of 100 shares is used
and the plan says so.

flat_by (default 15:10 IST, or "flat_by" in trader-in/config.json): out by
then, win or lose. Brokers square off intraday (MIS) positions around
15:15-15:20, and may charge for it. "min_reward_risk" in the config (default
1.0) only warns here; trader-in-risk enforces it.

A stop is a plan, not a guarantee: a gap, a circuit limit or a fast market can
fill past it. Exit codes: plan 0 = a plan, 1 = refused or an error. show 0 = a
plan exists.
"""

import argparse
import datetime
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, ROUND_HALF_UP

UA = "Mozilla/5.0 (compatible; trader-in-skill/1.0; +local)"
BACKOFF = 5.0
HOSTS = ("query2", "query1")
INTERVALS = {"1m": 60, "5m": 300}
DEFAULTS = {"flat_by": "15:10", "min_reward_risk": 1.0, "exchange": "NSE", "tick_size": 0.05}
ATR_BARS = 14
MIN_RISK_PCT = Decimal("0.05")     # risk under 0.05% of the price is inside the spread's noise
TICK = Decimal("0.05")             # NSE cash-segment tick for most stocks
PAISE = Decimal("0.01")
REFERENCE_QTY = 100
EPOCH = datetime.datetime(1970, 1, 1)
IST = datetime.timedelta(hours=5, minutes=30)     # India has no daylight saving time
SUFFIX = {"NSE": ".NS", "BSE": ".BO"}
NOTE = "A stop is a plan, not a guarantee: a gap, a circuit limit or a fast market can fill past it."
COST_NOTE = "Costs: intraday equity (NSE), rates as of 2026 from your config or the defaults; check your broker's contract note."
# same keys and defaults as trader-in-broker (ticket.py): percent values are percents of turnover
COST_DEFAULTS = {"brokerage_flat": 20.0, "brokerage_pct": 0.03, "stt_sell_pct": 0.025, "txn_pct": 0.00297,
                 "sebi_pct": 0.0001, "gst_pct": 18.0, "stamp_buy_pct": 0.003}

# NSE equity-segment trading holidays. THIS LIST MUST BE CHECKED AGAINST THE NSE
# HOLIDAY CIRCULAR EVERY YEAR: dates move and NSE can add or change them. 2026 is the
# full list this pack was written with; 2027 holds only the fixed-date holidays that
# fall on a weekday (the rest comes from the circular, via trader-in/holidays.json,
# {"YYYY-MM-DD": "name"}, which is merged over this list). Muhurat trading on Diwali
# (2026-11-08, a Sunday) is a special session and is treated as closed. No early closes.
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
    "2027-01-26": "Republic Day",
    "2027-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
}
HOLIDAYS_FILE = os.path.join("trader-in", "holidays.json")
OPEN = datetime.time(9, 15)
CLOSE = datetime.time(15, 30)


class PlanError(Exception):
    pass


# ---------------------------------------------------------------- time (IST = UTC+5:30, no DST)

def to_ist(utc):
    return utc.replace(tzinfo=None) + IST


def ist_to_utc(local):
    return local - IST


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)


def utc_of(ts):
    return EPOCH + datetime.timedelta(seconds=int(ts))


def ts_to_ist(ts):
    return to_ist(utc_of(ts))


def parse_now(text):
    """--now -> naive UTC. A time without an offset is IST."""
    if not text:
        return utc_now()
    t = text.strip()
    if t.upper().endswith(" IST"):
        t = t[:-4].strip()
    if re.match(r"^\d{1,2}:\d{2}$", t):
        t = "%s %s" % (to_ist(utc_now()).date().isoformat(), t.zfill(5))
    t = t.replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise PlanError('--now wants an IST time like "2026-10-19 10:15" (or ...Z for UTC)')
    if dt.tzinfo is None:
        return ist_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def parse_hhmm(text, what):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(text))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise PlanError("%s wants an IST time like 15:10, not %r" % (what, text))
    return datetime.time(int(m.group(1)), int(m.group(2)))


def parse_clock(text, what):
    """9:50 AM, 09:50, 3:05 PM -> time."""
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*([AaPp][Mm])?\s*$", str(text))
    if not m:
        raise PlanError("%s wants a time like 9:50 AM, not %r" % (what, text))
    h, mi = int(m.group(1)), int(m.group(2))
    if m.group(3):
        if not 1 <= h <= 12:
            raise PlanError("%s wants a time like 9:50 AM, not %r" % (what, text))
        h = h % 12 + (12 if m.group(3).upper() == "PM" else 0)
    if h > 23 or mi > 59:
        raise PlanError("%s wants a time like 9:50 AM, not %r" % (what, text))
    return datetime.time(h, mi)


def hm(t):
    return "%02d:%02d" % (t.hour, t.minute)


def ampm(t):
    h = t.hour % 12 or 12
    return "%d:%02d %s" % (h, t.minute, "AM" if t.hour < 12 else "PM")


def holidays():
    """The built-in NSE list merged with the optional trader-in/holidays.json."""
    out = dict(NSE_HOLIDAYS)
    try:
        with open(HOLIDAYS_FILE, encoding="utf-8") as fh:
            extra = json.load(fh)
        if isinstance(extra, dict):
            out.update({str(k): str(v) for k, v in extra.items()})
    except (OSError, ValueError):
        pass
    return out


def session(d):
    """(open_time, close_time) in IST, or None if closed all day. No early closes on NSE."""
    if d.weekday() >= 5 or d.isoformat() in holidays():
        return None
    return OPEN, CLOSE


# ---------------------------------------------------------------- money math (Decimal, to the 0.05 tick)

def D(x, what="a number"):
    try:
        if isinstance(x, float):
            return Decimal(repr(x))
        s = str(x).strip()
        for junk in ("Rs.", "Rs", "rs", "₹", "INR", "$"):
            s = s.replace(junk, "")
        return Decimal(s.strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        raise PlanError("%s is not a number: %r" % (what, x))


def on_tick(x, tick=TICK, rounding=ROUND_HALF_UP):
    """Round to a multiple of the tick (default half up)."""
    return ((D(x) / tick).quantize(Decimal(1), rounding=rounding) * tick).quantize(PAISE)


def tick_up(x, tick=TICK):
    """Nearest tick, half up: entries, targets, the opening range."""
    return on_tick(x, tick, ROUND_HALF_UP)


def tick_down(x, tick=TICK):
    """A long's stop: round down, away from the entry."""
    return on_tick(x, tick, ROUND_FLOOR)


def inr(x, places=2):
    """Indian digit grouping: 1234567.5 -> 12,34,567.50."""
    d = D(x)
    q = d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP) if places else d.quantize(Decimal(1))
    whole, _, frac = format(abs(q), "f").partition(".")
    if len(whole) > 3:
        head, tail, groups = whole[:-3], whole[-3:], []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if q < 0 else "") + whole + ("." + frac if places else "")


def money(x):
    return "Rs " + inr(x)


def num(x):
    """1, 1.5, 2.25: a Decimal without trailing zeros."""
    s = format(D(x).normalize(), "f")
    return s


def ratio(x):
    """reward:risk for people: 1.0, 1.5, 1.37."""
    s = "%.2f" % float(x)
    return s[:-1] if s.endswith("0") else s


WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}


def parse_stop(text):
    t = str(text).strip().lower()
    if t in ("or-mid", "or_mid", "mid", "or-midpoint"):
        return "or_mid", None
    if t in ("or-low", "or_low", "low"):
        return "or_low", None
    m = re.match(r"^(price|pct|atr):\s*(?:rs\.?|₹)?\s*([0-9][0-9,]*\.?[0-9]*)$", t)
    if not m:
        raise PlanError("--stop is or-mid, or-low, price:X, pct:X or atr:K (got %r)" % text)
    kind, val = m.group(1), D(m.group(2), "--stop")
    if val <= 0:
        raise PlanError("--stop %s needs a number above 0" % kind)
    if kind == "pct" and val >= 100:
        raise PlanError("--stop pct:X needs X under 100")
    return kind, val


def parse_target(text):
    t = str(text).strip()
    m = re.match(r"^([0-9]*\.?[0-9]+)\s*[Rr]$", t)
    if m:
        r = D(m.group(1), "--target")
        if r <= 0:
            raise PlanError("--target needs an R multiple above 0, like 1R or 2R")
        return "r", r
    m = re.match(r"^price:\s*(?:rs\.?|₹)?\s*([0-9][0-9,]*\.?[0-9]*)$", t.lower())
    if m:
        return "price", D(m.group(1), "--target")
    raise PlanError("--target is 2R, 1R, 1.5R ... or price:X (got %r)" % text)


def r_label(r):
    n = int(r) if r == r.to_integral_value() else None
    return "%sR (%s times the risk)" % (num(r), WORDS.get(n, num(r)))


def compute(entry, stop_rule, stop_param, target_rule, target_param, or_high=None, or_low=None,
            atr=None, atr_bars=None, tick=TICK):
    """The stop, the target and the risk, in exact ticks. Raises PlanError with the reason."""
    e = tick_up(entry, tick)
    if e <= 0:
        raise PlanError("the entry price must be above Rs 0")
    detail = ""
    if stop_rule in ("or_mid", "or_low"):
        if or_high is None or or_low is None:
            raise PlanError("an %s stop needs the opening range (--or-high and --or-low)" % stop_rule.replace("_", "-"))
        oh, ol = tick_up(or_high, tick), tick_up(or_low, tick)
        if oh <= ol:
            raise PlanError("the opening-range high %s must be above its low %s" % (money(oh), money(ol)))
        if stop_rule == "or_mid":
            raw = (oh + ol) / 2
            label = "opening-range midpoint"
            detail = "(%s + %s) / 2 = %s" % (money(oh), money(ol), money(raw))
        else:
            raw, label = ol, "opening-range low"
    elif stop_rule == "price":
        raw, label = stop_param, "your price"
    elif stop_rule == "pct":
        raw = e * (1 - stop_param / 100)
        label = "%s%% under the entry" % num(stop_param)
        detail = "%s x (1 - %s%%) = %s" % (money(e), num(stop_param), money(raw))
    elif stop_rule == "atr":
        if atr is None:
            raise PlanError("an atr stop needs the session's bars")
        a = D(round(atr, 6))
        raw = e - stop_param * a
        label = "%s x ATR(%d) under the entry" % (num(stop_param), atr_bars)
        detail = "ATR Rs %s over the %d bars to the entry%s" % (
            num(a.quantize(Decimal("0.0001"))), atr_bars, " (fewer than 14 so far)" if atr_bars < ATR_BARS else "")
    else:
        raise PlanError("unknown stop rule %r" % stop_rule)
    stop = tick_down(raw, tick)
    if stop != D(raw):
        detail = (detail + ", rounded down to the tick" if detail else "%s rounded down to the tick" % money(raw))
    if stop >= e:
        raise PlanError("the stop %s (%s) is at or above the entry %s: a long's stop goes under the entry"
                        % (money(stop), label, money(e)))
    if stop <= 0:
        raise PlanError("the stop works out to %s: pick a stop above Rs 0" % money(stop))
    risk = e - stop
    floor_risk = e * MIN_RISK_PCT / 100
    if risk < floor_risk:
        raise PlanError("the stop is %s under the entry, less than 0.05%% of the price (%s on %s): too tight to "
                        "survive the spread, normal wiggle would stop you out. Widen it."
                        % (money(risk), money(floor_risk.quantize(PAISE, rounding=ROUND_HALF_UP)), money(e)))
    if target_rule == "r":
        target = tick_up(e + target_param * risk, tick)
        t_label = r_label(target_param)
    else:
        target = tick_up(target_param, tick)
        t_label = None
    if target <= e:
        raise PlanError("the target %s is at or below the entry %s: a long's target goes above it"
                        % (money(target), money(e)))
    rr = ((target - e) / risk).quantize(PAISE, rounding=ROUND_HALF_UP)
    if t_label is None:
        t_label = "your price (%sR)" % ratio(rr)
    return {"entry": e, "stop": stop, "stop_label": label, "stop_detail": detail, "target": target,
            "target_r": target_param if target_rule == "r" else rr, "target_label": t_label,
            "risk": risk, "reward_risk": rr}


# ---------------------------------------------------------------- costs (intraday equity, NSE)

def trade_costs(buy_value, sell_value, cfg=None):
    """Round-trip intraday costs: brokerage (min of the flat fee and the percent, per executed
    order), STT on the sell side, exchange transaction charge, SEBI fee, GST on (brokerage +
    transaction + SEBI), stamp duty on the buy side. Same function as trader-in-broker/ticket.py."""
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


def cost_plan(c, qty, cfg=None, tick=TICK):
    """R gross and net of the round-trip costs, for qty shares. `c` is compute()'s answer.
    Net risk = the loss at the stop plus the costs of that round trip; net reward = the gain
    at the target minus the costs of that round trip; the break-even is the first tick at
    which the gain covers its own round-trip costs."""
    e, s, t = float(c["entry"]), float(c["stop"]), float(c["target"])
    at_stop = trade_costs(e * qty, s * qty, cfg)
    at_target = trade_costs(e * qty, t * qty, cfg)
    gross_risk = (e - s) * qty
    gross_reward = (t - e) * qty
    net_risk = gross_risk + at_stop["total"]
    net_reward = gross_reward - at_target["total"]
    be, p = None, c["entry"]
    for _ in range(4000):
        p = p + tick
        if (float(p) - e) * qty >= trade_costs(e * qty, float(p) * qty, cfg)["total"]:
            be = p
            break
    return {"qty": qty, "gross_risk": round(gross_risk, 2), "gross_reward": round(gross_reward, 2),
            "costs_at_stop": at_stop, "costs_at_target": at_target,
            "net_risk": round(net_risk, 2), "net_reward": round(net_reward, 2),
            "net_reward_risk": round(net_reward / net_risk, 2) if net_risk > 0 else None,
            "gross_reward_risk": float(c["reward_risk"]),
            "break_even": float(be) if be is not None else None}


# ---------------------------------------------------------------- bars for ATR (same reader as trader-in-entry)

def _open_url(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _sleep(seconds):
    time.sleep(seconds)


def yahoo_get(path):
    """query2 first, query1 on 429 or 5xx; one retry after a pause on 429."""
    last = "no answer"
    for host in HOSTS:
        url = "https://%s.finance.yahoo.com%s" % (host, path)
        for attempt in (0, 1):
            try:
                return _open_url(url)
            except urllib.error.HTTPError as e:
                code, body = e.code, None
                try:
                    if code == 404:     # Yahoo says why in the body: an unknown ticker
                        body = e.read().decode("utf-8", "replace")
                except Exception:
                    body = None
                finally:
                    e.close()
                if code == 404:
                    if body:
                        return body
                    raise PlanError("Yahoo has no chart at %s (HTTP 404)" % url.split("?")[0])
                last = "HTTP %d" % code
                if code == 429 and attempt == 0:
                    _sleep(BACKOFF)
                    continue
                if code == 429 or code >= 500:
                    break
                raise PlanError("Yahoo answered HTTP %d for %s" % (code, url.split("?")[0]))
            except urllib.error.URLError as e:
                last = "could not connect: %s" % (e.reason,)
                break
            except OSError as e:
                last = "network error: %s" % (e,)
                break
    raise PlanError("Yahoo did not answer (%s on query2 and query1): wait a minute and try again" % last)


def read_text(path):
    if path.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return fh.read()
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def split_symbol(sym, exchange="NSE"):
    """'reliance' -> ('RELIANCE', 'RELIANCE.NS'); 'M&M' -> ('M&M', 'M&M.NS'); 'TCS.BO' -> ('TCS', 'TCS.BO')."""
    s = str(sym).strip().upper()
    for suf in SUFFIX.values():
        if s.endswith(suf):
            return s[:-len(suf)], s
    if s.startswith("^"):
        return s, s
    return s, s + SUFFIX.get(str(exchange).upper(), ".NS")


def load_chart(sym, interval, day, offline=None, exchange="NSE"):
    base, ysym = split_symbol(sym, exchange)
    if offline:
        path = offline
        if os.path.isdir(offline):
            for name in (base + ".json", base + ".json.gz", ysym + ".json", ysym + ".json.gz"):
                path = os.path.join(offline, name)
                if os.path.exists(path):
                    break
        if not os.path.exists(path):
            raise PlanError("no offline file %s" % path)
        try:
            text = read_text(path)
        except (OSError, ValueError) as e:
            raise PlanError("could not read %s: %s" % (path, e))
    else:
        back = (to_ist(utc_now()).date() - day).days
        rng = "1d" if back <= 0 else "5d" if back <= 6 else "1mo" if back <= 28 else "60d"
        if interval == "1m" and back > 6:
            raise PlanError("Yahoo keeps 1-minute bars for about a week")
        text = yahoo_get("/v8/finance/chart/%s?range=%s&interval=%s" % (urllib.parse.quote(ysym, safe="^"), rng, interval))
    try:
        data = json.loads(text)
        res = data["chart"]["result"]
    except (ValueError, KeyError, TypeError):
        raise PlanError("Yahoo returned something unexpected for %s" % sym)
    if not res:
        err = (data.get("chart") or {}).get("error") or {}
        raise PlanError("Yahoo has no data for %s: %s" % (sym, err.get("description") or "unknown ticker"))
    r = res[0] or {}
    meta = r.get("meta") or {}
    if str(meta.get("symbol") or ysym).upper() != ysym:
        raise PlanError("the chart file holds %s, not %s" % (meta.get("symbol"), ysym))
    q = ((r.get("indicators") or {}).get("quote") or [{}])[0] or {}

    def at(key, i):
        arr = q.get(key) or []
        return arr[i] if i < len(arr) else None

    bars = []
    for i, t in enumerate(r.get("timestamp") or []):
        c = at("close", i)
        if t is None or c is None:
            continue
        h, lo = at("high", i), at("low", i)
        bars.append({"t": int(t), "h": float(c if h is None else h), "l": float(c if lo is None else lo),
                     "c": float(c)})
    return {"bars": bars, "data_time": meta.get("regularMarketTime")}


def session_bars(chart, day, interval, upto_slot=None, now_utc=None):
    """Closed, on-grid bars of one IST session, oldest first (the live tick is dropped)."""
    step = INTERVALS[interval]
    s = session(day)
    if not s:
        return []
    open_dt = datetime.datetime.combine(day, s[0])
    close_dt = datetime.datetime.combine(day, s[1])
    if now_utc is None and chart.get("data_time"):
        now_utc = utc_of(chart["data_time"])
    local = to_ist(now_utc) if now_utc else None
    out = {}
    for b in chart["bars"]:
        if b["t"] % step:
            continue
        et = ts_to_ist(b["t"])
        if et.date() != day or not (open_dt <= et < close_dt):
            continue
        if local and et + datetime.timedelta(seconds=step) > local:
            continue
        slot = int((et - open_dt).total_seconds()) // step
        if upto_slot is not None and slot > upto_slot:
            continue
        out[slot] = b
    return [out[k] for k in sorted(out)]


def atr_of(bars, n=ATR_BARS):
    """Average true range of the last n bars (all of them if fewer). The first
    bar of the session uses its own high - low (no overnight gap)."""
    trs, prev = [], None
    for b in bars:
        tr = b["h"] - b["l"]
        if prev is not None:
            tr = max(tr, abs(b["h"] - prev), abs(b["l"] - prev))
        trs.append(tr)
        prev = b["c"]
    use = trs[-n:]
    return sum(use) / len(use), len(use)


# ---------------------------------------------------------------- plan

def read_json(path, what):
    if not path or not os.path.exists(path):
        raise PlanError("no %s at %s" % (what, path))
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise PlanError("%s is not valid JSON: %s" % (path, e))


def read_config(path):
    cfg = dict(DEFAULTS)
    if path and os.path.exists(path):
        doc = read_json(path, "config")
        for k in list(DEFAULTS) + list(COST_DEFAULTS) + ["max_loss_per_trade_inr", "qty"]:
            if doc.get(k) is not None:
                cfg[k] = doc[k]
    return cfg


def resolve_flat_by(day, explicit, cfg, entry_time):
    """(HH:MM, note). Flat-by must be before the 15:30 close; later than 15:15 meets the broker's square-off."""
    t = parse_hhmm(explicit or cfg.get("flat_by") or DEFAULTS["flat_by"], "--flat-by" if explicit else "flat_by")
    note = ""
    s = session(day) if day else None
    close = s[1] if s else CLOSE
    if t >= close:
        if explicit:
            raise PlanError("--flat-by %s is at or after the %s close on %s" % (hm(t), ampm(close), day))
        raise PlanError("flat_by %s in the config is at or after the %s close" % (hm(t), ampm(close)))
    if t > datetime.time(15, 15):
        note = ("brokers square off intraday (MIS) positions around 15:15-15:20, so the broker may close it "
                "before this time, and may charge a fee for doing so")
    if entry_time and entry_time >= t:
        raise PlanError("the entry at %s is at or after your flat-by %s: there is no time left to hold it"
                        % (ampm(entry_time), hm(t)))
    return hm(t), note


def gather(a):
    """The entry facts, from trader-in/entry.json or the flags."""
    if a.symbol and a.from_path:
        raise PlanError("use --from or --symbol, not both")
    if a.side in ("sell", "short"):
        raise PlanError("this pack plans longs only: no stops above a short entry. Plan a buy instead.")
    if a.symbol:
        if a.entry is None:
            raise PlanError("--symbol needs --entry PRICE")
        if (a.or_high is None) != (a.or_low is None):
            raise PlanError("give both --or-high and --or-low, or neither")
        info = {"symbol": a.symbol.upper(), "entry": a.entry, "setup": a.setup or ("orb" if a.or_high is not None else "level"),
                "date": a.date, "entry_time": a.time, "entry_bar": a.entry_bar, "interval": a.interval or "5m",
                "or_high": a.or_high, "or_low": a.or_low, "or_minutes": a.or_minutes, "source": "flags",
                "exchange": a.exchange}
    else:
        path = a.from_path or "trader-in/entry.json"
        doc = read_json(path, "entry (run /trader-in-entry first, or give --symbol and --entry)")
        if str(doc.get("side") or "buy").lower() not in ("buy", "long"):
            raise PlanError("%s is a %s: this pack plans longs only" % (path, doc.get("side")))
        if doc.get("status") != "triggered" and a.entry is None:
            raise PlanError("%s says %s is %s, not triggered: plan once it triggers, or give --entry PRICE to plan ahead"
                            % (path, doc.get("symbol"), doc.get("status") or "unknown"))
        orr = doc.get("opening_range") or {}
        info = {"symbol": str(doc.get("symbol") or "").upper(), "entry": a.entry if a.entry is not None else doc.get("price"),
                "setup": a.setup or doc.get("setup") or "orb", "date": a.date or doc.get("date"),
                "entry_time": a.time or (doc.get("time") if a.entry is None else None),
                "entry_bar": a.entry_bar if a.entry_bar is not None else (doc.get("bar_index") if a.entry is None else None),
                "interval": a.interval or doc.get("interval") or "5m",
                "or_high": a.or_high if a.or_high is not None else orr.get("high"),
                "or_low": a.or_low if a.or_low is not None else orr.get("low"),
                "or_minutes": orr.get("minutes") or a.or_minutes, "source": path,
                "exchange": a.exchange or doc.get("exchange")}
        if not info["symbol"] or info["entry"] is None:
            raise PlanError("%s has no symbol or price" % path)
    if info["interval"] not in INTERVALS:
        raise PlanError("interval is 5m or 1m")
    return info


def pick_qty(a, cfg, risk):
    """(qty, basis): --qty, else max_loss_per_trade_inr / risk, else a reference size."""
    if a.qty is not None:
        if a.qty < 1:
            raise PlanError("--qty must be a whole number of shares, 1 or more")
        return int(a.qty), "flag"
    if cfg.get("qty"):
        return max(1, int(cfg["qty"])), "config qty"
    ml = cfg.get("max_loss_per_trade_inr")
    if ml:
        try:
            q = int(D(ml, "max_loss_per_trade_inr") / risk)
        except PlanError:
            q = 0
        if q >= 1:
            return q, "max_loss_per_trade_inr"
    return REFERENCE_QTY, "reference"


def build_plan(a, now_utc):
    info = gather(a)
    cfg = read_config(a.config)
    exchange = str(info.get("exchange") or cfg.get("exchange") or "NSE").upper()
    if exchange not in SUFFIX:
        raise PlanError("--exchange is NSE or BSE")
    info["symbol"] = split_symbol(info["symbol"], exchange)[0]
    tick = D(a.tick if a.tick is not None else cfg.get("tick_size") or "0.05", "the tick size")
    if tick <= 0:
        raise PlanError("the tick size must be above 0 (NSE stocks are mostly 0.05)")
    stop_text = a.stop
    if not stop_text:
        if info["setup"] != "orb":
            raise PlanError("a %s setup has no opening-range stop to default to: give --stop price:X, pct:X or atr:K"
                            % info["setup"])
        stop_text = "or-mid"
    stop_rule, stop_param = parse_stop(stop_text)
    target_rule, target_param = parse_target(a.target or "2R")
    day = None
    if info["date"]:
        try:
            day = datetime.date.fromisoformat(str(info["date"]))
        except ValueError:
            raise PlanError("date wants YYYY-MM-DD, not %r" % info["date"])
    else:
        day = to_ist(now_utc).date()
    entry_time = parse_clock(info["entry_time"], "the entry time") if info["entry_time"] else None
    atr = atr_n = None
    if stop_rule == "atr":
        chart = load_chart(info["symbol"], info["interval"], day, a.offline, exchange)
        bars = session_bars(chart, day, info["interval"], info["entry_bar"], parse_now(a.now) if a.now else None)
        if len(bars) < 3:
            raise PlanError("an atr stop needs at least 3 closed %s bars of %s on %s by the entry; found %d"
                            % (info["interval"], info["symbol"], day, len(bars)))
        atr, atr_n = atr_of(bars)
    c = compute(info["entry"], stop_rule, stop_param, target_rule, target_param, info["or_high"], info["or_low"],
                atr, atr_n, tick)
    flat_by, flat_note = resolve_flat_by(day, a.flat_by, cfg, entry_time)
    orr = None
    if info["or_high"] is not None and info["or_low"] is not None:
        orr = {"high": float(tick_up(info["or_high"], tick)), "low": float(tick_up(info["or_low"], tick)),
               "minutes": int(info["or_minutes"] or 15)}
    qty, qty_basis = pick_qty(a, cfg, c["risk"])
    costs = cost_plan(c, qty, cfg, tick)
    costs["qty_basis"] = qty_basis
    plan = {"created_by": "trader-in-exit", "symbol": info["symbol"], "exchange": exchange,
            "side": "buy", "date": day.isoformat(),
            "setup": info["setup"], "entry": float(c["entry"]),
            "entry_time": ampm(entry_time) if entry_time else None,
            "entry_bar": info["entry_bar"], "interval": info["interval"], "opening_range": orr,
            "stop": float(c["stop"]), "stop_rule": stop_rule, "stop_label": c["stop_label"],
            "target": float(c["target"]), "target_r": float(c["target_r"]), "target_label": c["target_label"],
            "risk_per_share": float(c["risk"]), "reward_risk": float(c["reward_risk"]), "flat_by": flat_by,
            "stop_detail": c["stop_detail"], "tick": float(tick), "product": "MIS",
            "net_reward_risk": costs["net_reward_risk"], "costs": costs,
            "created_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "note": NOTE, "costs_note": COST_NOTE}
    if atr is not None:
        plan["atr"] = round(atr, 4)
        plan["atr_bars"] = atr_n
    warnings = []
    if flat_note:
        warnings.append("Flat-by %s: %s." % (flat_by, flat_note))
    mrr = cfg.get("min_reward_risk")
    try:
        if mrr is not None and c["reward_risk"] < D(mrr):
            warnings.append("Reward:risk %s is under your min_reward_risk %s in the config: trader-risk checks that."
                            % (ratio(c["reward_risk"]), num(D(mrr))))
    except PlanError:
        pass
    if qty_basis == "reference":
        warnings.append("Costs use a reference size of %d shares: give --qty N (or max_loss_per_trade_inr in the "
                        "config) for your size, because the brokerage is capped per order." % REFERENCE_QTY)
    if costs["net_reward_risk"] is not None and costs["net_reward_risk"] < 1.0 <= float(c["reward_risk"]):
        warnings.append("Net of costs the reward:risk is %s, under 1: costs eat a lot of this trade at %d shares."
                        % (ratio(costs["net_reward_risk"]), qty))
    if not session(day):
        warnings.append("The NSE is closed on %s (%s): plan for a trading day." % (
            day.isoformat(), "weekend" if day.weekday() >= 5 else holidays().get(day.isoformat())))
    today = to_ist(now_utc).date()
    if day != today:
        warnings.append("This plan is for %s, not today (%s)." % (day.isoformat(), today.isoformat()))
    return plan, warnings


def describe(plan):
    day = datetime.date.fromisoformat(plan["date"])
    setup = {"orb": "opening-range breakout", "level": "close above a level"}.get(plan["setup"], plan["setup"])
    e = D(plan["entry"])
    risk = D(plan["risk_per_share"])
    pct = (risk / e * 100).quantize(PAISE, rounding=ROUND_HALF_UP)
    when = ""
    if plan.get("entry_time"):
        when = " at %s" % plan["entry_time"]
        if plan.get("entry_bar") is not None:
            when += " (bar %d)" % plan["entry_bar"]
    out = ["Exit plan: %s long, %s, %s on %s bars" % (
        plan["symbol"], day.strftime("%a %Y-%m-%d"), setup, "5-minute" if plan["interval"] == "5m" else "1-minute")]
    out.append("  Entry         %s%s" % (money(plan["entry"]), when))
    out.append("  Stop          %s  %s%s" % (money(plan["stop"]), plan["stop_label"],
                                             (": " + plan["stop_detail"]) if plan.get("stop_detail") else ""))
    out.append("  Target        %s  %s" % (money(plan["target"]), plan["target_label"]))
    out.append("  Risk a share  %s (%s%% of the entry)" % (money(plan["risk_per_share"]), pct))
    cs = plan.get("costs")
    if cs and cs.get("net_reward_risk") is not None:
        out.append("  Reward:risk   %s gross, %s net of costs (%d shares)" % (
            ratio(plan["reward_risk"]), ratio(cs["net_reward_risk"]), cs["qty"]))
        out.append("  Costs         %s round trip if stopped out, %s if the target fills; break-even %s" % (
            money(cs["costs_at_stop"]["total"]), money(cs["costs_at_target"]["total"]),
            money(cs["break_even"]) if cs.get("break_even") is not None else "n/a"))
        out.append("  Net risk      %s = %s at the stop + %s costs" % (
            money(cs["net_risk"]), money(cs["gross_risk"]), money(cs["costs_at_stop"]["total"])))
        out.append("  Net reward    %s = %s at the target - %s costs" % (
            money(cs["net_reward"]), money(cs["gross_reward"]), money(cs["costs_at_target"]["total"])))
    else:
        out.append("  Reward:risk   %s" % ratio(plan["reward_risk"]))
    out.append("  Flat by       %s IST, win or lose: no overnight hold (intraday MIS)" % plan["flat_by"])
    out.append("Set before the entry. If price hits the stop, you are out; never move it further away.")
    out.append(NOTE)
    if cs:
        out.append(plan.get("costs_note") or COST_NOTE)
    return out


def cmd_plan(a):
    now = parse_now(a.now)
    plan, warnings = build_plan(a, now)
    if a.write:
        d = os.path.dirname(a.write)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.write, "w", encoding="utf-8") as fh:
            json.dump(plan, fh, indent=2)
            fh.write("\n")
    if a.json:
        print(json.dumps(dict(plan, warnings=warnings), indent=2))
        return 0
    for line in describe(plan):
        print(line)
    for w in warnings:
        print("Note: " + w)
    if a.write:
        print("Wrote %s." % a.write)
    print("Next: /trader-in-timemachine replays it, then /trader-in-budget sizes it to your max loss. "
          "Nothing was placed.")
    return 0


def cmd_show(a):
    if not os.path.exists(a.plan):
        print("No plan at %s yet. Make one: exit.py plan --write" % a.plan)
        return 1
    plan = read_json(a.plan, "plan")
    for k in ("symbol", "date", "entry", "stop", "target", "risk_per_share", "reward_risk", "flat_by"):
        if plan.get(k) is None:
            raise PlanError("%s is missing %r: make a new plan with exit.py plan --write" % (a.plan, k))
    if a.json:
        print(json.dumps(plan, indent=2))
        return 0
    for line in describe(dict({"setup": "orb", "interval": "5m", "stop_label": "", "target_label": ""}, **plan)):
        print(line)
    today = to_ist(parse_now(a.now)).date().isoformat()
    if plan["date"] != today:
        print("Note: this plan is for %s, not today (%s)." % (plan["date"], today))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Exit Planner (trader-in-exit): the stop and target before the entry.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("plan", help="set the stop and target")
    p.add_argument("--from", dest="from_path", metavar="PATH", help="entry.json to plan from (default trader-in/entry.json)")
    p.add_argument("--symbol")
    p.add_argument("--exchange", type=str.upper, choices=["NSE", "BSE"], help="NSE (default) or BSE")
    p.add_argument("--entry", type=float, help="entry price (or a plan-ahead price with --from)")
    p.add_argument("--or-high", type=float)
    p.add_argument("--or-low", type=float)
    p.add_argument("--or-minutes", type=int, default=15)
    p.add_argument("--setup", choices=["orb", "level"])
    p.add_argument("--date", help="session date YYYY-MM-DD (default: the entry's, or today)")
    p.add_argument("--time", help="entry time, e.g. 9:50 AM")
    p.add_argument("--entry-bar", type=int)
    p.add_argument("--interval", choices=["5m", "1m"])
    p.add_argument("--side", default="buy", choices=["buy", "long", "sell", "short"], help="buy only")
    p.add_argument("--stop", help="or-mid (orb default), or-low, price:X, pct:X, atr:K")
    p.add_argument("--target", help="2R (default), 1R, 1.5R, price:X")
    p.add_argument("--qty", type=int, help="shares, for the cost estimate (default: from max_loss_per_trade_inr, else 100)")
    p.add_argument("--tick", type=float, help="tick size (default 0.05, or tick_size in the config)")
    p.add_argument("--flat-by", help="HH:MM IST (default: config flat_by, 15:10)")
    p.add_argument("--config", default="trader-in/config.json")
    p.add_argument("--offline", metavar="PATH", help="saved Yahoo chart JSON for an atr stop")
    p.add_argument("--now", help='pretend it is this IST time, e.g. "2026-10-19 09:55"')
    p.add_argument("--write", nargs="?", const="trader-in/plan.json", metavar="PATH",
                   help="save the plan (default trader-in/plan.json)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("show", help="print the current plan")
    p.add_argument("--plan", default="trader-in/plan.json")
    p.add_argument("--now")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"plan": cmd_plan, "show": cmd_show}[a.cmd](a)
    except PlanError as e:
        print("exit.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
