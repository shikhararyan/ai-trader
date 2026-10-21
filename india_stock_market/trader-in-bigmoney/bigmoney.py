#!/usr/bin/env python3
"""Big-money tracker for trader-in-bigmoney. Standard library only.

Reads two kinds of PUBLIC disclosures on NSE and lays them out in plain rows:

  1. Bulk and block deals (end-of-day, static files):
       https://nsearchives.nseindia.com/content/equities/bulk.csv
       https://nsearchives.nseindia.com/content/equities/block.csv
     These hold the latest session only. NSE's snapshot API
     (https://www.nseindia.com/api/snapshot-capital-market-largedeal) is the
     best-effort backup, and NSE's historical report endpoints are tried for
     --from/--to ranges (they often answer 503 to scripts; the tool says so).
  2. Insider and promoter trade disclosures under SEBI's PIT (Prohibition of
     Insider Trading) Regulations, from NSE's corporate-insider-disclosures
     API, best effort (cookie warm-up, then the API, one plain line when it
     refuses):
       https://www.nseindia.com/api/corporates-pit?index=equities&symbol=RELIANCE&from_date=..&to_date=..

    python3 bigmoney.py index                      # one-screen summary of the latest session
    python3 bigmoney.py bulk                       # the latest bulk deals
    python3 bigmoney.py bulk --symbol RELIANCE --min-value-cr 5
    python3 bigmoney.py block
    python3 bigmoney.py insider --symbol RELIANCE --days 180
    python3 bigmoney.py new                        # only deals not shown at the last check
    python3 bigmoney.py bulk --offline DIR --json  # DIR holds saved bulk.csv, block.csv, ...

What these are, and are not:
  - PUBLIC disclosures, not inside information. A bulk deal is a trade in one
    scrip whose quantity is more than 0.5% of the company's listed equity
    shares in a day, published after the close. A block deal is a large
    negotiated trade in a special window. A PIT disclosure is a promoter,
    director, key managerial person or designated person (or a relative)
    telling the company about a trade, which the company then tells the
    exchange; the rules allow days between trade and publication.
  - They are late, partial and often not directional (market makers, funds
    rebalancing, a seller and a buyer matched at one price, gifts, pledges).
    This tool never says a stock will go up or down.

State: `new` remembers what it has shown in trader-in/state/bigmoney.json.
"""

import argparse
import csv
import datetime as _dt
import gzip
import http.cookiejar
import io
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (compatible; trader-in-skill/1.0; +local)"
HOME = "https://www.nseindia.com/"
BULK_CSV = "https://nsearchives.nseindia.com/content/equities/bulk.csv"
BLOCK_CSV = "https://nsearchives.nseindia.com/content/equities/block.csv"
SNAPSHOT = "https://www.nseindia.com/api/snapshot-capital-market-largedeal"
HIST_URL = "https://www.nseindia.com/api/historical/%s?from=%s&to=%s"       # bulk-deals | block-deals
PIT_URL = "https://www.nseindia.com/api/corporates-pit?index=equities%s&from_date=%s&to_date=%s"
MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}
LATE_DAYS = 7          # PIT: 2 trading days to tell the company, 2 more for the company to tell the exchange
STALE_DAYS = 10
CRORE = 1e7
MARKET_MODES = ("market purchase", "market sale")


class BigError(Exception):
    pass


# ---------------------------------------------------------------- small helpers

def indian_group(int_part):
    s = str(int_part)
    if len(s) <= 3:
        return s
    head, tail, pairs = s[:-3], s[-3:], []
    while len(head) > 2:
        pairs.insert(0, head[-2:])
        head = head[:-2]
    if head:
        pairs.insert(0, head)
    return ",".join(pairs + [tail])


def n_in(v):
    """1234567 -> '12,34,567'."""
    return "-" if v is None else ("-" if v < 0 else "") + indian_group("%d" % abs(round(v)))


def rs(v):
    """Rupees in crore for big values: 'Rs 13.6 Cr', 'Rs 85.0 lakh', or plain rupees."""
    if v is None:
        return "-"
    if abs(v) >= CRORE:
        return "Rs %s Cr" % ("%.1f" % (v / CRORE) if abs(v) < 100 * CRORE else n_in(v / CRORE))
    if abs(v) >= 1e5:
        return "Rs %.1f lakh" % (v / 1e5)
    return "Rs " + n_in(v)


def to_iso(text):
    """'19-OCT-2026', '19-Oct-2026', '18-Feb-2026 19:06' -> '2026-10-19'; None if unreadable."""
    m = re.match(r"^\s*(\d{1,2})-([A-Za-z]{3})-(\d{4})", text or "")
    if not m or m.group(2).upper() not in MONTHS:
        return None
    try:
        return _dt.date(int(m.group(3)), MONTHS[m.group(2).upper()], int(m.group(1))).isoformat()
    except ValueError:
        return None


def dmy(d):
    return d.strftime("%d-%m-%Y")


def fnum(s):
    try:
        return float(str(s).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def clean(s):
    return re.sub(r"\s+", " ", (s or "").strip())


# ---------------------------------------------------------------- fetching

class Http(object):
    """GETs with a browser-like User-Agent and Referer, and a cookie jar. warm() visits the NSE homepage once
    for cookies; NSE's /api/ endpoints may refuse a request without them (or without a human)."""

    def __init__(self, offline=None, timeout=30):
        self.offline, self.timeout, self.warmed = offline, timeout, False
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def _get(self, url, headers):
        req = urllib.request.Request(url, headers=dict({"User-Agent": UA, "Accept-Encoding": "gzip"}, **headers))
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                data = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip" or data[:2] == b"\x1f\x8b":
                    data = gzip.decompress(data)
                return data.decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            raise BigError("HTTP %s from %s" % (exc.code, urllib.parse.urlsplit(url).netloc))
        except urllib.error.URLError as exc:
            if "CERTIFICATE_VERIFY_FAILED" in str(exc.reason):
                raise BigError("this Python has no CA bundle (macOS: run 'Install Certificates.command', or set SSL_CERT_FILE)")
            raise BigError("could not reach %s: %s" % (urllib.parse.urlsplit(url).netloc, exc.reason))
        except (OSError, EOFError) as exc:
            raise BigError("could not read %s: %s" % (urllib.parse.urlsplit(url).netloc, exc))

    def offline_file(self, name):
        path = os.path.join(self.offline, name)
        if not os.path.isfile(path):
            raise BigError("offline: no file %s" % path)
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def static(self, url, name):
        if self.offline:
            return self.offline_file(name)
        return self._get(url, {"Referer": HOME, "Accept": "text/csv,*/*"})

    def warm(self):
        if self.warmed or self.offline:
            return
        self.warmed = True
        try:
            self._get(HOME, {"Accept": "text/html"})
        except BigError:
            pass                                    # the homepage often answers 403 to scripts; the API may still work

    def api(self, url, name):
        if self.offline:
            return self.offline_file(name)
        self.warm()
        text = self._get(url, {"Referer": HOME, "Accept": "application/json, text/plain, */*"})
        if not text.lstrip().startswith(("{", "[")):
            raise BigError("NSE answered with a web page, not data (it blocks scripts at times)")
        return text


# ---------------------------------------------------------------- parsing

def parse_csv(text, kind):
    """NSE bulk.csv / block.csv -> deals. 'NO RECORDS' rows give an empty list."""
    deals = []
    reader = csv.reader(io.StringIO(text))
    head = None
    for row in reader:
        if not row or not any(c.strip() for c in row):
            continue
        if head is None:
            head = [clean(c).lower() for c in row]
            if "symbol" not in head:
                raise BigError("%s.csv is not in the layout I know (columns: %s)" % (kind, ", ".join(head)[:80]))
            continue
        if clean(row[0]).upper().startswith("NO RECORD"):
            continue
        r = dict(zip(head, row))
        d = deal(kind, r.get("date"), r.get("symbol"), r.get("security name"), r.get("client name"), r.get("buy/sell"),
                 r.get("quantity traded"), r.get("trade price / wght. avg. price"), r.get("remarks"))
        if d:
            deals.append(d)
    return deals


def deal(kind, date, symbol, name, client, side, qty, price, remarks):
    q, p = fnum(qty), fnum(price)
    iso = to_iso(date)
    side = clean(side).upper()
    if not iso or not symbol or q is None or side not in ("BUY", "SELL"):
        return None
    return {"kind": kind, "date": iso, "symbol": clean(symbol).upper(), "name": clean(name), "client": clean(client),
            "side": side, "qty": int(q), "price": p, "value": round(q * p, 2) if p is not None else None,
            "remarks": clean(remarks) if clean(remarks) not in ("-", "") else ""}


def parse_snapshot(text):
    """NSE snapshot API -> (bulk deals, block deals)."""
    try:
        doc = json.loads(text)
    except ValueError:
        raise BigError("the snapshot reply was not JSON")
    def conv(rows, kind):
        out = []
        for r in rows or []:
            d = deal(kind, r.get("date"), r.get("symbol"), r.get("name"), r.get("clientName"), r.get("buySell"),
                     r.get("qty"), r.get("watp"), r.get("remarks"))
            if d:
                out.append(d)
        return out
    return conv(doc.get("BULK_DEALS_DATA"), "bulk"), conv(doc.get("BLOCK_DEALS_DATA"), "block")


def parse_historical(text, kind):
    """The historical report endpoints answer {"data": [{BD_DT_DATE, BD_SYMBOL, ...}]}. Layout not verified
    (the endpoint was unreachable when this was written), so unknown rows are skipped, never guessed."""
    try:
        rows = json.loads(text).get("data", [])
    except (ValueError, AttributeError):
        raise BigError("the historical reply was not JSON")
    out = []
    for r in rows:
        d = deal(kind, r.get("BD_DT_DATE") or r.get("mTIMESTAMP"), r.get("BD_SYMBOL"), r.get("BD_SCRIP_NAME"),
                 r.get("BD_CLIENT_NAME"), r.get("BD_BUY_SELL"), r.get("BD_QTY_TRD"), r.get("BD_TP_WATP"), r.get("BD_REMARKS"))
        if d:
            out.append(d)
    return out


def parse_pit(text):
    """corporates-pit rows -> insider disclosures."""
    try:
        rows = json.loads(text).get("data", [])
    except (ValueError, AttributeError):
        raise BigError("the insider reply was not JSON")
    out = []
    for r in rows:
        sym = clean(r.get("symbol")).upper()
        if not sym:
            continue
        t_from, t_to = to_iso(r.get("acqfromDt")), to_iso(r.get("acqtoDt"))
        filed = to_iso(r.get("date"))
        txn = clean(r.get("tdpTransactionType"))
        qty, val = fnum(r.get("secAcq")), fnum(r.get("secVal"))
        if val is None or val == 0:
            val = fnum(r.get("buyValue")) if txn.lower() == "buy" else fnum(r.get("sellValue"))
        mode = clean(r.get("acqMode"))
        lag = (_dt.date.fromisoformat(filed) - _dt.date.fromisoformat(t_to)).days if filed and t_to else None
        out.append({"symbol": sym, "company": clean(r.get("company")), "person": clean(r.get("acqName")),
                    "category": clean(r.get("personCategory")), "security": clean(r.get("secType")),
                    "transaction": txn, "mode": mode, "qty": int(qty) if qty is not None else None,
                    "value": val, "before_pct": fnum(r.get("befAcqSharesPer")), "after_pct": fnum(r.get("afterAcqSharesPer")),
                    "trade_from": t_from, "trade_to": t_to, "filed": filed, "lag_days": lag,
                    "market": mode.lower() in MARKET_MODES, "derivative": clean(r.get("derivativeType")) not in ("", "-"),
                    "xbrl": r.get("xbrl") or ""})
    out.sort(key=lambda r: (r["filed"] or "", r["trade_to"] or ""), reverse=True)
    return out


# ---------------------------------------------------------------- analysis

def flags(deals):
    """Add plain-language flags per deal: a matched cross, and the same client on both sides."""
    by_sym = {}
    for d in deals:
        by_sym.setdefault((d["date"], d["symbol"]), []).append(d)
    for rows in by_sym.values():
        clients = {}
        for d in rows:
            clients.setdefault(d["client"], set()).add(d["side"])
        for d in rows:
            d["flags"] = []
            if len(clients[d["client"]]) == 2:
                d["flags"].append("same client bought and sold: likely intraday or arbitrage, not a view")
            opp = [o for o in rows if o["side"] != d["side"] and o["qty"] == d["qty"] and o["price"] == d["price"]
                   and o["client"] != d["client"]]
            if opp:
                d["flags"].append("matched against %s at the same size and price: likely a cross, not a market move"
                                  % opp[0]["client"])
    return deals


def select(deals, symbol=None, side=None, min_value_cr=None, min_qty=None, watch=()):
    out = []
    for d in deals:
        if symbol and d["symbol"] != symbol.upper():
            continue
        if side and d["side"] != side.upper():
            continue
        if min_value_cr and (d["value"] or 0) < min_value_cr * CRORE:
            continue
        if min_qty and d["qty"] < min_qty:
            continue
        out.append(d)
    out.sort(key=lambda d: (d["date"], d["value"] or 0), reverse=True)
    for d in out:
        d["watched"] = d["symbol"] in watch
    return out


def insider_summary(rows):
    """Market buys and sales only (gifts, pledges, off-market, ESOP and derivatives are not a view)."""
    summ = {"market_buy_value": 0.0, "market_sell_value": 0.0, "market_buys": 0, "market_sells": 0, "other": 0,
            "by_category": {}}
    for r in rows:
        if not r["market"] or r["derivative"]:
            summ["other"] += 1
            continue
        v = r["value"] or 0.0
        cat = summ["by_category"].setdefault(r["category"] or "Other", {"buy": 0.0, "sell": 0.0})
        if r["transaction"].lower() == "buy":
            summ["market_buy_value"] += v
            summ["market_buys"] += 1
            cat["buy"] += v
        elif r["transaction"].lower() == "sell":
            summ["market_sell_value"] += v
            summ["market_sells"] += 1
            cat["sell"] += v
        else:
            summ["other"] += 1
    return summ


# ---------------------------------------------------------------- state and watchlist

def load_state(path):
    if path and os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            pass
    return {"seen": []}


def save_state(path, state):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
        fh.write("\n")


def deal_key(d):
    return "|".join(str(x) for x in (d["kind"], d["date"], d["symbol"], d["client"], d["side"], d["qty"], d["price"]))


def watchlist(a):
    syms = set()
    for path, key in ((a.portfolio, "positions"), (a.watchlist, None)):
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError, TypeError):
            continue
        items = doc.get(key, []) if key and isinstance(doc, dict) else \
            doc.get("symbols", doc.get("tickers", doc.get("watchlist", []))) if isinstance(doc, dict) else doc
        for it in items or []:
            s = it.get("ticker") or it.get("symbol") if isinstance(it, dict) else it
            if s:
                syms.add(str(s).upper().replace(".NS", ""))
    return syms


# ---------------------------------------------------------------- loading deals

def load_deals(http, kind, a):
    """-> (deals, [notes]). Static CSV first, then the snapshot API; a --from/--to range tries the historical report."""
    notes = []
    if a.date_from:
        end = a.date_to or a.date_from
        name = "bulk-deals" if kind == "bulk" else "block-deals"
        try:
            text = http.api(HIST_URL % (name, urllib.parse.quote(a.date_from), urllib.parse.quote(end)), "hist-%s.json" % kind)
            deals = parse_historical(text, kind)
            if deals:
                return deals, ["from NSE's historical report endpoint (layout unverified)"]
            notes.append("NSE's historical report returned no rows for %s to %s" % (a.date_from, end))
        except BigError as exc:
            notes.append("NSE's historical report endpoint is not reachable from scripts (%s); showing the latest "
                         "session instead. For older days use NSE's Bulk & Block Deals report page in a browser, or "
                         "let `new` build your own history over time." % exc)
    csv_url, name = (BULK_CSV, "bulk.csv") if kind == "bulk" else (BLOCK_CSV, "block.csv")
    deals = []
    try:
        deals = parse_csv(http.static(csv_url, name), kind)
        src = "NSE static file %s" % csv_url.rsplit("/", 1)[-1]
    except BigError as exc:
        notes.append("static %s failed (%s)" % (name, exc))
        src = None
    if not deals:
        try:
            snap_bulk, snap_block = parse_snapshot(http.api(SNAPSHOT, "largedeal.json"))
            snap = snap_bulk if kind == "bulk" else snap_block
            if snap:
                deals, src = snap, "NSE snapshot API (best effort)"
                if src and kind == "block":
                    notes.append("the static block.csv has no records for the latest session; the snapshot API "
                                 "shows the most recent block deals it holds (see their dates)")
        except BigError as exc:
            notes.append("NSE snapshot API failed (%s)" % exc)
    if src:
        notes.insert(0, "source: " + src)
    return flags(deals), notes


# ---------------------------------------------------------------- output

def describe(d):
    line = "%-4s %-12s %s sh @ Rs %s = %s  %s" % (d["side"], d["symbol"], n_in(d["qty"]),
                                                  "{:,.2f}".format(d["price"]) if d["price"] is not None else "-",
                                                  rs(d["value"]), d["client"])
    return line


def render_deals(deals, kind, notes, limit, symbol=None):
    out = []
    if not deals:
        out.append("No %s deals found%s." % (kind, (" for %s in the data I could read (the latest session)" % symbol) if symbol else ""))
    else:
        days = sorted({d["date"] for d in deals}, reverse=True)
        out.append("%s deals on NSE, %s (%d rows%s)" % (kind.capitalize(), ", ".join(days[:3]) + ("..." if len(days) > 3 else ""),
                                                      len(deals), ", showing %d" % limit if len(deals) > limit else ""))
        out.append("")
        for d in deals[:limit]:
            mark = " [on your list]" if d.get("watched") else ""
            out.append("  " + describe(d) + mark + ("  (%s)" % d["remarks"] if d["remarks"] else ""))
            for f in d.get("flags", []):
                out.append("       note: " + f)
    for n in notes:
        out.append("")
        out.append(("Source: " + n[8:]) if n.startswith("source: ") else "note: " + n)
    return out


DISCLAIMER = ("These are public disclosures, not inside information: bulk deals are published after the close, "
              "PIT filings days after the trade. They are not a reason to trade by themselves. Education and "
              "tooling, not financial advice.")


def render_insider(rows, symbol, a, summ, today):
    out = []
    if not rows:
        out.append("No insider (SEBI PIT) disclosures found for %s in the last %d days." % (symbol or "any symbol", a.days))
    else:
        out.append("SEBI PIT insider/promoter disclosures, %s, %d rows (newest first)" % (symbol or "all symbols", len(rows)))
        out.append("")
        for r in rows[:a.limit]:
            tr = r["trade_from"] if r["trade_from"] == r["trade_to"] else "%s to %s" % (r["trade_from"], r["trade_to"])
            late = "  LATE" if r["lag_days"] is not None and r["lag_days"] > LATE_DAYS else ""
            out.append("  %s  %-4s %-26s %-18s %s | %s sh, %s | stake %s%% -> %s%% | traded %s, filed %s (%s days)%s" % (
                r["symbol"], r["transaction"].upper()[:4], r["person"][:26], r["category"][:18], r["mode"],
                n_in(r["qty"]), rs(r["value"]), "-" if r["before_pct"] is None else "%g" % r["before_pct"],
                "-" if r["after_pct"] is None else "%g" % r["after_pct"], tr, r["filed"],
                "?" if r["lag_days"] is None else r["lag_days"], late))
        out.append("")
        out.append("Market purchases %d (%s), market sales %d (%s); %d other rows (gifts, pledges, off-market, ESOP, "
                   "derivatives) are not counted as a view." % (summ["market_buys"], rs(summ["market_buy_value"]),
                                                                  summ["market_sells"], rs(summ["market_sell_value"]),
                                                                  summ["other"]))
        for cat, v in sorted(summ["by_category"].items()):
            out.append("   %-22s bought %s, sold %s" % (cat, rs(v["buy"]), rs(v["sell"])))
        newest = rows[0]["filed"]
        if newest and (today - _dt.date.fromisoformat(newest)).days > STALE_DAYS:
            out.append("")
            out.append("note: the newest filing here is dated %s, %d days ago. NSE's insider API lags or returns "
                       "partial data at times; check the company's announcements on nseindia.com before concluding "
                       "there is nothing newer." % (newest, (today - _dt.date.fromisoformat(newest)).days))
    return out


# ---------------------------------------------------------------- commands

def cmd_bulk_block(a, kind):
    http = Http(a.offline)
    deals, notes = load_deals(http, kind, a)
    watch = watchlist(a)
    rows = select(deals, a.symbol, a.side, a.min_value_cr, a.min_qty, watch)
    if a.json:
        print(json.dumps({"kind": kind, "notes": notes, "deals": rows}, indent=2))
    else:
        print("\n".join(render_deals(rows, kind, notes, a.limit, a.symbol)))
        print("\n" + DISCLAIMER)
    return 0 if rows else 1


def cmd_insider(a, today):
    if not a.symbol and not a.all_symbols:
        raise BigError("say which stock: insider --symbol RELIANCE (--all-symbols fetches everything and is slow)")
    http = Http(a.offline)
    sym = a.symbol.upper().replace(".NS", "") if a.symbol else None
    url = PIT_URL % (("&symbol=" + urllib.parse.quote(sym)) if sym else "", dmy(today - _dt.timedelta(days=a.days)), dmy(today))
    text = http.api(url, "pit-%s.json" % (sym or "all"))
    rows = parse_pit(text)
    cutoff = (today - _dt.timedelta(days=a.days)).isoformat()
    rows = [r for r in rows if (r["filed"] or r["trade_to"] or "") >= cutoff]
    if a.market_only:
        rows = [r for r in rows if r["market"] and not r["derivative"]]
    summ = insider_summary(rows)
    if a.json:
        print(json.dumps({"symbol": sym, "summary": summ, "rows": rows}, indent=2))
    else:
        print("\n".join(render_insider(rows, sym, a, summ, today)))
        print("\n" + "SEBI's PIT Regulations (2015) make promoters, directors, key managerial personnel and designated "
              "persons disclose trades above Rs 10 lakh in a quarter within two trading days; the company passes it to the "
              "exchange within two more. " + DISCLAIMER)
    return 0 if rows else 1


def cmd_index(a):
    http = Http(a.offline)
    bulk, bnotes = load_deals(http, "bulk", a)
    block, knotes = load_deals(http, "block", a)
    watch = watchlist(a)
    summary = {"bulk_rows": len(bulk), "block_rows": len(block),
               "bulk_dates": sorted({d["date"] for d in bulk}), "block_dates": sorted({d["date"] for d in block})}
    syms = {}
    for d in bulk + block:
        s = syms.setdefault(d["symbol"], {"symbol": d["symbol"], "name": d["name"], "buy": 0.0, "sell": 0.0, "rows": 0})
        s["buy" if d["side"] == "BUY" else "sell"] += d["value"] or 0
        s["rows"] += 1
    top = sorted(syms.values(), key=lambda s: s["buy"] + s["sell"], reverse=True)[:a.limit]
    hits = sorted(s for s in syms if s in watch)
    if a.json:
        print(json.dumps(dict(summary, top=top, on_your_list=hits, notes=bnotes + knotes), indent=2))
        return 0 if bulk or block else 1
    out = ["Bulk and block deals, latest session%s" % ((": " + ", ".join(summary["bulk_dates"][-1:] or summary["block_dates"][-1:])) if bulk or block else ""),
           "  bulk deal rows: %d   block deal rows: %d" % (len(bulk), len(block)), ""]
    if top:
        out.append("Biggest by traded value (buy + sell):")
        for s in top:
            out.append("  %-12s %-28s bought %s, sold %s, %d rows" % (s["symbol"], s["name"][:28], rs(s["buy"]), rs(s["sell"]), s["rows"]))
    if hits:
        out.append("")
        out.append("On your list: " + ", ".join(hits))
    for n in bnotes + knotes:
        if not n.startswith("source:"):
            out.append("")
            out.append("note: " + n)
    out.append("")
    out.append("Next: `bulk --symbol X` or `insider --symbol X`. " + DISCLAIMER)
    print("\n".join(out))
    return 0 if bulk or block else 1


def cmd_new(a):
    http = Http(a.offline)
    state = load_state(a.state)
    seen = set(state.get("seen", []))
    fresh = []
    for kind in ("bulk", "block"):
        deals, _notes = load_deals(http, kind, a)
        fresh += [d for d in deals if deal_key(d) not in seen]
    watch = watchlist(a)
    if a.only_watch:
        fresh = [d for d in fresh if d["symbol"] in watch]
    fresh = select(fresh, a.symbol, None, a.min_value_cr, a.min_qty, watch)
    if not a.no_save:
        state["seen"] = sorted(seen | {deal_key(d) for d in fresh})[-5000:]
        save_state(a.state, state)
    if a.json:
        print(json.dumps({"new": fresh}, indent=2))
    elif fresh:
        print("NEW bulk/block deals since the last check (%d):" % len(fresh))
        for d in fresh[:a.limit]:
            print("  %s %s %s%s" % (d["date"], d["kind"], describe(d), " [on your list]" if d.get("watched") else ""))
        print("\n" + DISCLAIMER)
    else:
        print("Nothing new since the last check.")
    return 0 if fresh else 1


def build_parser():
    ap = argparse.ArgumentParser(description="NSE bulk/block deals and SEBI PIT insider disclosures (trader-in-bigmoney).")
    sub = ap.add_subparsers(dest="cmd")

    def common(p, deals=True):
        p.add_argument("--offline", metavar="DIR", help="read saved bulk.csv, block.csv, largedeal.json, pit-<SYMBOL>.json from DIR")
        p.add_argument("--json", action="store_true")
        p.add_argument("--limit", type=int, default=40)
        p.add_argument("--portfolio", default="trader-in/portfolio.json")
        p.add_argument("--watchlist", default="trader-in/watchlist.json")
        p.add_argument("--today", help="pin today's date (YYYY-MM-DD)")
        if deals:
            p.add_argument("--symbol")
            p.add_argument("--min-value-cr", type=float, help="only deals worth at least this many Rs crore")
            p.add_argument("--min-qty", type=int)
            p.add_argument("--from", dest="date_from", metavar="DD-MM-YYYY", help="try NSE's historical report (often unreachable)")
            p.add_argument("--to", dest="date_to", metavar="DD-MM-YYYY")

    p = sub.add_parser("index", help="one-screen summary of the latest session")
    common(p)
    for name, help_ in (("bulk", "bulk deals"), ("block", "block deals")):
        p = sub.add_parser(name, help=help_)
        common(p)
        p.add_argument("--side", choices=["buy", "sell", "BUY", "SELL"])
    p = sub.add_parser("insider", help="SEBI PIT insider/promoter disclosures for a stock")
    common(p, deals=False)
    p.add_argument("--symbol")
    p.add_argument("--all-symbols", action="store_true", help="every company (a large download)")
    p.add_argument("--days", type=int, default=90)
    p.add_argument("--market-only", action="store_true", help="only market purchases and sales (no gifts, pledges, ESOP)")
    p = sub.add_parser("new", help="only deals not shown at the last check")
    common(p)
    p.add_argument("--state", default="trader-in/state/bigmoney.json")
    p.add_argument("--only-watch", action="store_true", help="only symbols in your portfolio or watchlist")
    p.add_argument("--no-save", action="store_true")
    return ap


def main(argv=None):
    ap = build_parser()
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        today = _dt.date.fromisoformat(a.today) if a.today else _dt.date.today()
        if a.cmd in ("bulk", "block"):
            return cmd_bulk_block(a, a.cmd)
        if a.cmd == "insider":
            return cmd_insider(a, today)
        if a.cmd == "index":
            return cmd_index(a)
        return cmd_new(a)
    except BigError as exc:
        print("bigmoney: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
