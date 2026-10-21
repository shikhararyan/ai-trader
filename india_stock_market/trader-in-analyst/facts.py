#!/usr/bin/env python3
"""Results reader for trader-in-analyst. Standard library only.

India has no free, official, machine-readable equivalent of SEC's XBRL
"company facts" API. NSE and BSE publish results as filings and PDFs, and
their web APIs need cookies and block bots. So this tool reads two unofficial
free sources, and says so every time:

  1. screener.in public company page (HTML), parsed with html.parser:
       https://www.screener.in/company/RELIANCE/consolidated/
     falling back to the standalone page when there is no consolidated one.
     Quarterly results table (Sales or Revenue, Operating Profit, OPM %,
     Net Profit, EPS), plus the top ratios (market cap, P/E, ...).
  2. Yahoo Finance fundamentals-timeseries (JSON, no crumb needed today):
       https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/RELIANCE.NS
     Quarterly revenue, operating income, net income, EPS. It has gaps
     (whole quarters missing) and its "operating income" is defined
     differently from Screener's operating profit.

HTML scraping can break the day the site changes its markup. When the table
cannot be found the tool says so in one line and tries the next source; it
never guesses a number.

    python3 facts.py RELIANCE
    python3 facts.py RELIANCE TCS --quarters 8
    python3 facts.py HDFCBANK --json
    python3 facts.py RELIANCE TCS INFY --metrics trader-in/metrics.json
    python3 facts.py M&M --standalone          # prefer the standalone statement
    python3 facts.py RELIANCE --source yahoo   # skip Screener

What it builds, from Rs crore figures: sales, operating profit and margin,
net profit and margin, EPS, QoQ growth (vs the quarter before) and YoY growth
(vs the same quarter a year earlier), and the last four quarters (TTM).
Fiscal labels assume the usual April-March Indian financial year (Q1 FY27 =
quarter ended June 2026); a company with another year end gets wrong labels.
Banks and NBFCs report "Revenue" and "Financing Profit": their margins are
not comparable with other companies and the tool says so.

--offline DIR reads screener-<SYMBOL>-consolidated.html,
screener-<SYMBOL>-standalone.html and yahoo-<SYMBOL>.json from DIR.

Numbers only: this tool never says whether a stock is a buy. Education and
tooling, not financial advice.
"""

import argparse
import datetime as _dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

USER_AGENT = "Mozilla/5.0 (compatible; trader-in-skill/1.0; +local)"
SCREENER_URL = "https://www.screener.in/company/%s/%s"          # symbol, "consolidated/" or ""
YAHOO_URL = ("https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/%s"
             "?type=quarterlyTotalRevenue,quarterlyOperatingIncome,quarterlyNetIncome,quarterlyDilutedEPS"
             "&period1=1500000000&period2=%d")
NSE_RESULTS = "https://www.nseindia.com/companies-listing/corporate-filings-financial-results"
CRORE = 1e7
STALE_DAYS = 135   # a quarter ends, results follow within 45 days (60 for Q4); a bit over a quarter is late


class FactsError(Exception):
    pass


class NotFound(FactsError):
    pass


# ---------------------------------------------------------------- fetching

class Fetcher(object):
    def __init__(self, offline=None, pause=1.0):
        self.offline, self.pause, self._last = offline, pause, 0.0

    def get(self, url, name):
        if self.offline:
            path = os.path.join(self.offline, name)
            if not os.path.isfile(path):
                raise NotFound("offline: no file %s" % path)
            with open(path, encoding="utf-8") as fh:
                return fh.read()
        gap = time.time() - self._last
        if gap < self.pause:
            time.sleep(self.pause - gap)
        self._last = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise NotFound("404 at %s" % url)
            raise FactsError("HTTP %s for %s" % (exc.code, url))
        except urllib.error.URLError as exc:
            host = urllib.parse.urlsplit(url).netloc
            if "CERTIFICATE_VERIFY_FAILED" in str(exc.reason):
                raise FactsError("could not verify %s's certificate: this Python has no CA bundle (macOS: run "
                                 "'Install Certificates.command' from the Python folder, or set SSL_CERT_FILE)" % host)
            raise FactsError("could not reach %s: %s" % (host, exc.reason))


# ---------------------------------------------------------------- screener.in HTML

def _clean(text):
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def number(text):
    """'1,234' -> 1234.0, '-12.5' -> -12.5, '17%' -> 17.0, '' -> None."""
    t = _clean(text).replace(",", "").replace("%", "").replace("₹", "").replace("Rs.", "").strip()
    if not t or t in ("-", "--"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


class ScreenerParser(HTMLParser):
    """Reads the title, the top ratios and the quarterly results table out of a screener.in company page."""

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self.ratios = {}                 # name -> text
        self._in_ratios = False
        self._li = None                  # [name_parts, value_parts]
        self._span = None                # "name" | "number" | None
        self.sec_depth = 0               # inside <section id="quarters">
        self.in_head = False
        self.in_body = False
        self.dates = []                  # data-date-key per column
        self._th = None
        self.rows = []                   # [(label, [cell text])]
        self._row = None
        self._cell = None
        self._cell_is_label = False
        self.basis_text = ""             # the "Consolidated / Figures in Rs. Crores" line
        self._in_sub = False
        self._sub = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class") or ""
        if tag == "title":
            self._in_title = True
        if tag == "ul" and a.get("id") == "top-ratios":
            self._in_ratios = True
        if self._in_ratios:
            if tag == "li":
                self._li = [[], []]
            elif tag == "span" and self._li is not None:
                self._span = "name" if "name" in cls.split() else "number" if "number" in cls.split() else None
        if tag == "section":
            if a.get("id") == "quarters" and not self.sec_depth:
                self.sec_depth = 1
            elif self.sec_depth:
                self.sec_depth += 1
        if not self.sec_depth:
            return
        if tag == "p" and "sub" in cls.split() and not self.basis_text and not self.in_body:
            self._in_sub, self._sub = True, []
        elif tag == "thead":
            self.in_head = True
        elif tag == "tbody":
            self.in_body = True
        elif tag == "th" and self.in_head and a.get("data-date-key"):
            self.dates.append(a["data-date-key"])
        elif tag == "tr" and self.in_body:
            self._row = []
        elif tag == "td" and self._row is not None:
            self._cell = []
            self._cell_is_label = "text" in cls.split() and not self._row

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if self._in_ratios:
            if tag == "span":
                self._span = None
            elif tag == "li" and self._li is not None:
                name = _clean(" ".join(self._li[0]))
                if name:
                    self.ratios[name] = _clean(" / ".join(self._li[1]))
                self._li = None
            elif tag == "ul":
                self._in_ratios = False
        if tag == "section" and self.sec_depth:
            self.sec_depth -= 1
        if not self.sec_depth and tag != "section":
            return
        if tag == "p" and self._in_sub:
            self._in_sub = False
            self.basis_text = _clean(" ".join(self._sub))
        elif tag == "thead":
            self.in_head = False
        elif tag == "tbody":
            self.in_body = False
        elif tag == "td" and self._cell is not None:
            text = _clean("".join(self._cell))
            if self._cell_is_label:
                self._row.append(("label", re.sub(r"\s*\+$", "", text).strip()))
            else:
                self._row.append(("cell", text))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            row, self._row = self._row, None
            if row and row[0][0] == "label":
                self.rows.append((row[0][1], [c[1] for c in row[1:] if c[0] == "cell"]))

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._li is not None and self._span:
            self._li[0 if self._span == "name" else 1].append(data)
        if self._in_sub:
            self._sub.append(data)
        if self._cell is not None:
            self._cell.append(data)


def parse_screener(html):
    """-> {"name", "basis", "dates", "rows": {label: [numbers]}, "ratios": {...}} or raises FactsError."""
    p = ScreenerParser()
    try:
        p.feed(html)
        p.close()
    except Exception as exc:                                   # HTMLParser is lenient, but be sure
        raise FactsError("could not read the Screener page: %s" % exc)
    if not p.dates or not p.rows:
        raise FactsError("no quarterly results table found on the Screener page (the page layout may have "
                         "changed, or this company has no results listed)")
    rows = {}
    for label, cells in p.rows:
        vals = [number(c) for c in cells]
        if any(v is not None for v in vals) and len(vals) == len(p.dates):
            rows.setdefault(label, vals)
    if not rows:
        raise FactsError("the Screener results table had no numbers I could read")
    name = re.split(r"\s+share price", _clean(p.title))[0].strip() or None
    basis = "standalone" if "standalone" in p.basis_text.lower().split("/")[0].lower() or \
        (p.basis_text.lower().startswith("standalone")) else "consolidated"
    if not re.search(r"consolidated|standalone", p.basis_text, re.I):
        basis = "unknown"
    return {"name": name, "basis": basis, "dates": p.dates, "rows": rows, "ratios": p.ratios,
            "units": "Rs crore" if re.search(r"crore", p.basis_text, re.I) else "Rs crore (assumed)"}


SALES_LABELS = ("Sales", "Revenue")
OP_LABELS = ("Operating Profit", "Financing Profit")
OPM_LABELS = ("OPM %", "Financing Margin %")


def _pick(rows, labels):
    for l in labels:
        if l in rows:
            return rows[l], l
    return None, None


def screener_quarters(parsed):
    """{end: {sales, operating_profit, net_profit, eps, opm_reported}} in Rs crore."""
    rows = parsed["rows"]
    sales, sales_label = _pick(rows, SALES_LABELS)
    op, op_label = _pick(rows, OP_LABELS)
    opm, _ = _pick(rows, OPM_LABELS)
    net, _ = _pick(rows, ("Net Profit",))
    eps, _ = _pick(rows, ("EPS in Rs",))
    if sales is None and net is None:
        raise FactsError("the Screener table has neither Sales/Revenue nor Net Profit rows")
    q = {}
    for i, end in enumerate(parsed["dates"]):
        q[end] = {"revenue": sales[i] if sales else None, "operating_profit": op[i] if op else None,
                  "opm_reported": opm[i] if opm else None, "net_profit": net[i] if net else None,
                  "eps": eps[i] if eps else None}
    parsed["bank"] = sales_label == "Revenue" or op_label == "Financing Profit"
    return q


# ---------------------------------------------------------------- yahoo fundamentals-timeseries

def parse_yahoo(text):
    try:
        doc = json.loads(text)
        results = doc["timeseries"]["result"] or []
    except (ValueError, KeyError, TypeError):
        raise FactsError("Yahoo's fundamentals reply was not what I expected")
    keymap = {"quarterlyTotalRevenue": "revenue", "quarterlyOperatingIncome": "operating_profit",
              "quarterlyNetIncome": "net_profit", "quarterlyDilutedEPS": "eps"}
    q, other = {}, set()
    for r in results:
        typ = (r.get("meta", {}).get("type") or [None])[0]
        if typ not in keymap:
            continue
        for item in r.get(typ, []) or []:
            if not item or item.get("periodType") not in (None, "3M"):
                continue
            raw = (item.get("reportedValue") or {}).get("raw")
            if raw is None:
                continue
            if item.get("currencyCode") not in (None, "INR"):
                other.add(item["currencyCode"])       # e.g. USD: not converted, never mixed with Rs crore
                continue
            v = raw if typ == "quarterlyDilutedEPS" else raw / CRORE
            q.setdefault(item["asOfDate"], {})[keymap[typ]] = v
    if not q:
        raise FactsError("Yahoo reports this symbol in %s, not INR (not converted)" % "/".join(sorted(other))
                         if other else "Yahoo has no quarterly results for this symbol")
    for end, v in q.items():
        for k in ("revenue", "operating_profit", "net_profit", "eps"):
            v.setdefault(k, None)
        v["opm_reported"] = None
    name = None
    return {"name": name, "basis": "as reported by Yahoo (attributable-to-owners vs total profit may differ from Screener)", "quarters": q,
            "units": "Rs crore", "ratios": {}}


# ---------------------------------------------------------------- numbers

def _date(s):
    return _dt.date.fromisoformat(s)


def fiscal_label(end):
    """Indian financial year runs April-March: quarter ended 2026-06-30 is Q1 FY27."""
    d = _date(end)
    qn = {6: "Q1", 9: "Q2", 12: "Q3", 3: "Q4"}.get(d.month)
    if qn is None:
        return ""
    fy = d.year + 1 if d.month > 3 else d.year
    return "%s FY%02d" % (qn, fy % 100)


def pct(a, b):
    """Growth in percent. None when either side is missing or the base is zero or negative
    (a swing from a loss to a profit is not a percentage)."""
    if a is None or b is None or b <= 0:
        return None
    return round(100.0 * (a - b) / b, 1)


def margin(part, whole):
    if part is None or not whole or whole <= 0:
        return None
    return round(100.0 * part / whole, 1)


def _match(q, end, days, slack=12):
    target = _date(end) - _dt.timedelta(days=days)
    best = None
    for e in q:
        gap = abs((_date(e) - target).days)
        if gap <= slack and (best is None or gap < best[0]):
            best = (gap, e)
    return q[best[1]] if best else None


def analyse(parsed, quarters=6, name=None):
    """Every number in the report, as a dict. Money is in Rs crore."""
    q = parsed["quarters"] if "quarters" in parsed else screener_quarters(parsed)
    if not q:
        raise FactsError("no quarters to report")
    ends = sorted(q, reverse=True)[:quarters]
    rows = []
    for end in ends:
        c = q[end]
        prev = _match(q, end, 91)
        yago = _match(q, end, 365)
        r, op, ni, eps = c["revenue"], c["operating_profit"], c["net_profit"], c["eps"]
        opm = margin(op, r)                   # Screener's own OPM % is rounded to a whole number
        if opm is None:
            opm = c.get("opm_reported")
        if parsed.get("bank"):
            opm = None                        # a bank's "financing profit" margin is not an operating margin
        rows.append({
            "end": end, "fiscal": fiscal_label(end),
            "revenue": r, "operating_profit": op, "net_profit": ni,
            "eps": round(eps, 2) if eps is not None else None,
            "operating_margin": opm, "net_margin": margin(ni, r),
            "revenue_yoy": pct(r, (yago or {}).get("revenue")), "revenue_qoq": pct(r, (prev or {}).get("revenue")),
            "operating_profit_yoy": pct(op, (yago or {}).get("operating_profit")),
            "net_profit_yoy": pct(ni, (yago or {}).get("net_profit")),
            "net_profit_qoq": pct(ni, (prev or {}).get("net_profit")),
            "eps_yoy": pct(eps, (yago or {}).get("eps")), "eps_qoq": pct(eps, (prev or {}).get("eps")),
            "has_prev": prev is not None, "has_year_ago": yago is not None})
    ttm = {}
    last4 = sorted(q)[-4:]
    if len(last4) == 4 and (_date(last4[-1]) - _date(last4[0])).days < 300:
        for key, out in (("revenue", "revenue"), ("net_profit", "net_profit"), ("eps", "eps")):
            vals = [q[e][key] for e in last4]
            if all(v is not None for v in vals):
                ttm[out] = round(sum(vals), 2)
    return {"entity": name or parsed.get("name"), "basis": parsed.get("basis"), "units": parsed.get("units"),
            "bank": bool(parsed.get("bank")), "rows": rows, "ttm": ttm, "ratios": parsed.get("ratios", {}),
            "source": parsed.get("source")}


def stale_note(result, today=None):
    """A note when the newest quarter is old enough that newer results have probably been filed."""
    if not result["rows"]:
        return None
    latest = _date(result["rows"][0]["end"])
    today = today or _dt.date.today()
    if (today - latest).days > STALE_DAYS:
        return ("The newest quarter here ended %s, %d days ago. Newer results are probably filed: check the "
                "company's announcements on NSE (%s) before relying on this." % (latest, (today - latest).days, NSE_RESULTS))
    return None


# ---------------------------------------------------------------- words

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


def crore(v):
    """Rs crore with Indian digit grouping: 309468 -> 'Rs 3,09,468 Cr'."""
    if v is None:
        return "n/a"
    s = "%.0f" % abs(v) if abs(v) >= 100 else "%.1f" % abs(v)
    whole, _, frac = s.partition(".")
    out = indian_group(whole) + ("." + frac if frac else "")
    return "%sRs %s Cr" % ("-" if v < 0 else "", out)


def changes(result):
    """Plain sentences: what changed in the latest quarter."""
    rows = result["rows"]
    if not rows:
        return []
    cur = rows[0]
    prev = rows[1] if len(rows) > 1 and cur["has_prev"] else None
    out = []
    word = "revenue" if result.get("bank") else "sales"
    label = "Quarter ending %s%s" % (cur["end"], " (%s)" % cur["fiscal"] if cur["fiscal"] else "")
    line = "%s: %s %s" % (label, word, crore(cur["revenue"]))
    if cur["revenue_yoy"] is not None:
        line += " (%+.1f%% vs a year earlier" % cur["revenue_yoy"]
        line += ", %+.1f%% vs the quarter before)" % cur["revenue_qoq"] if cur["revenue_qoq"] is not None else ")"
    line += ", net profit %s" % crore(cur["net_profit"])
    if cur["net_profit_yoy"] is not None:
        line += " (%+.1f%% YoY" % cur["net_profit_yoy"]
        line += ", %+.1f%% QoQ)" % cur["net_profit_qoq"] if cur["net_profit_qoq"] is not None else ")"
    elif cur["net_profit"] is not None and cur["has_year_ago"]:
        line += " (YoY growth not meaningful: the year-ago base was zero or a loss)"
    if cur["eps"] is not None:
        line += ", EPS Rs %.2f" % cur["eps"]
        if cur["eps_yoy"] is not None:
            line += " (%+.1f%% YoY)" % cur["eps_yoy"]
    out.append(line + ".")
    for key, name in (("operating_margin", "Operating margin"),
                      ("net_margin", "Net margin")):
        if cur[key] is None:
            continue
        s = "%s %.1f%%" % (name, cur[key])
        if prev and prev[key] is not None:
            s += " (%+.1f points vs the quarter before)" % (cur[key] - prev[key])
        out.append(s + ".")
    if (cur["net_profit"] is not None and cur["operating_profit"] is not None and not result.get("bank")
            and cur["net_profit"] > cur["operating_profit"]):
        out.append("Net profit is above operating profit: it includes income outside the business (other "
                   "income, investment gains, tax items). Read the results filing before calling it growth.")
    if result.get("bank"):
        out.append("Bank/NBFC: revenue includes interest income and 'financing profit' is not an operating "
                   "profit in the usual sense, so no operating margin is shown; do not compare the net margin "
                   "with a non-financial company's.")
    out.append("Many businesses are seasonal (festive quarters, monsoon, year-end): compare with a year earlier first.")
    return out


# ---------------------------------------------------------------- output

def _num(v, nd=0):
    if v is None:
        return "-"
    s = ("%." + str(nd) + "f") % abs(v)
    whole, _, frac = s.partition(".")
    return ("-" if v < 0 else "") + indian_group(whole) + ("." + frac if frac else "")


def _p(v):
    return "-" if v is None else "%+.1f%%" % v


def _pm(v):
    return "-" if v is None else "%.1f%%" % v


def render(symbol, result, links):
    who = "%s (%s)" % (result["entity"], symbol) if result["entity"] else symbol
    out = ["%s, Rs crore except EPS. Basis: %s. Source: %s." % (who, result["basis"] or "?", result["source"]), ""]
    out.append("%-11s %-8s %11s %8s %8s %7s %7s %10s %8s %8s %8s" % (
        "quarter end", "fiscal", "sales", "yoy", "qoq", "op mgn", "net mgn", "net profit", "yoy", "EPS", "EPS yoy"))
    for r in result["rows"]:
        out.append("%-11s %-8s %11s %8s %8s %7s %7s %10s %8s %8s %8s" % (
            r["end"], r["fiscal"], _num(r["revenue"]), _p(r["revenue_yoy"]), _p(r["revenue_qoq"]),
            _pm(r["operating_margin"]), _pm(r["net_margin"]), _num(r["net_profit"]), _p(r["net_profit_yoy"]),
            "-" if r["eps"] is None else "%.2f" % r["eps"], _p(r["eps_yoy"])))
    t = result["ttm"]
    if t:
        out.append("")
        out.append("Last 4 quarters: sales %s, net profit %s, EPS %s." % (
            crore(t.get("revenue")), crore(t.get("net_profit")),
            "Rs %.2f" % t["eps"] if t.get("eps") is not None else "-"))
    rat = result.get("ratios") or {}
    if rat:
        keep = [k for k in ("Market Cap", "Current Price", "Stock P/E", "ROCE", "ROE", "Book Value", "Dividend Yield") if k in rat]
        if keep:
            out.append("Top ratios (Screener, as of its page load): " + "; ".join("%s %s" % (k, rat[k]) for k in keep))
    out.append("")
    out.append("What changed:")
    for line in changes(result):
        out.append("  - " + line)
    out.append("")
    for l in links:
        out.append(l)
    note = stale_note(result, links_today[0] if links_today else None)
    if note:
        out.append("")
        out.append("NOTE: " + note)
    out.append("")
    out.append("Limits: unofficial free source scraped from a web page (layout changes can break it), figures are "
               "as Screener/Yahoo show them and can lag or differ from the exchange filing. Check the filing on "
               "NSE/BSE before relying on a number.")
    return "\n".join(out) + "\n"


links_today = []   # set by main(): the pinned "today" for the stale note


def metrics_row(symbol, result):
    rows = result["rows"]
    cur = rows[0] if rows else {}
    t = result["ttm"]
    return {"symbol": symbol, "name": result["entity"], "basis": result["basis"],
            "period_end": cur.get("end"), "fiscal": cur.get("fiscal"),
            "revenue_ttm_cr": t.get("revenue"), "net_profit_ttm_cr": t.get("net_profit"),
            "eps_ttm": t.get("eps"), "revenue_growth_yoy": cur.get("revenue_yoy"),
            "revenue_growth_qoq": cur.get("revenue_qoq"), "net_profit_growth_yoy": cur.get("net_profit_yoy"),
            "eps_growth_yoy": cur.get("eps_yoy"), "operating_margin": cur.get("operating_margin"),
            "net_margin": cur.get("net_margin"), "source": result["source"]}


# ---------------------------------------------------------------- getting one company

def sym_path(symbol):
    return urllib.parse.quote(symbol, safe="-")


def load_company(symbol, fetcher, source="auto", prefer_standalone=False, exchange="NSE"):
    """-> (analysis input dict, [links], [notes]). Tries Screener (consolidated, then standalone), then Yahoo."""
    notes, errors = [], []
    sp = sym_path(symbol)
    if source in ("auto", "screener"):
        order = [("standalone", ""), ("consolidated", "consolidated/")] if prefer_standalone \
            else [("consolidated", "consolidated/"), ("standalone", "")]
        for basis, suffix in order:
            try:
                html = fetcher.get(SCREENER_URL % (sp, suffix), "screener-%s-%s.html" % (symbol, basis))
                parsed = parse_screener(html)
            except NotFound:
                if basis == "consolidated" and not prefer_standalone:
                    notes.append("no consolidated page on Screener; using standalone")
                errors.append("Screener %s: no page" % basis)
                continue
            except FactsError as exc:
                errors.append("Screener %s: %s" % (basis, exc))
                continue
            if prefer_standalone and basis == "standalone" and parsed["basis"] == "consolidated":
                notes.append("the standalone page showed consolidated figures; labelled as the page says")
            parsed["source"] = "screener.in (%s page, HTML)" % parsed["basis"]
            return parsed, [("Screener page: " + SCREENER_URL % (sp, suffix)), "NSE financial results filings: " + NSE_RESULTS], notes
    if source in ("auto", "yahoo"):
        ysym = symbol + (".BO" if str(exchange).upper() == "BSE" else ".NS")
        try:
            text = fetcher.get(YAHOO_URL % (urllib.parse.quote(ysym, safe=".-"), int(time.time()) + 86400 * 30),
                               "yahoo-%s.json" % symbol)
            parsed = parse_yahoo(text)
            parsed["source"] = "Yahoo Finance fundamentals-timeseries (JSON; may skip quarters)"
            if errors:
                notes.append("Screener failed (%s); fell back to Yahoo, which has gaps and different operating-profit "
                             "definitions" % "; ".join(errors))
            return parsed, ["Yahoo symbol: " + ysym, "NSE financial results filings: " + NSE_RESULTS], notes
        except FactsError as exc:
            errors.append("Yahoo: %s" % exc)
    raise FactsError("; ".join(errors) or "no source available")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("symbols", nargs="*", help="NSE symbols, e.g. RELIANCE TCS M&M BAJAJ-AUTO")
    ap.add_argument("--quarters", type=int, default=6)
    ap.add_argument("--standalone", action="store_true", help="prefer the standalone statement over consolidated")
    ap.add_argument("--source", choices=["auto", "screener", "yahoo"], default="auto")
    ap.add_argument("--exchange", choices=["NSE", "BSE"], default="NSE", help="for the Yahoo suffix (.NS / .BO)")
    ap.add_argument("--metrics", metavar="FILE", help="merge a row per symbol into this JSON")
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--today", help="pin today's date (YYYY-MM-DD) for the staleness note")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not args.symbols:
        ap.print_help()
        return 2
    today = _dt.date.fromisoformat(args.today) if args.today else _dt.date.today()
    links_today[:] = [today]
    fetcher = Fetcher(offline=args.offline)
    results, rows, failed = [], [], 0
    for s in args.symbols:
        sym = s.upper().replace(".NS", "").replace(".BO", "")
        try:
            parsed, links, notes = load_company(sym, fetcher, args.source, args.standalone, args.exchange)
            result = analyse(parsed, quarters=args.quarters)
        except FactsError as exc:
            print("facts: %s: %s" % (sym, exc), file=sys.stderr)
            failed += 1
            continue
        result["notes"] = notes
        results.append({"symbol": sym, "result": result, "links": links, "changes": changes(result),
                        "note": stale_note(result, today)})
        rows.append(metrics_row(sym, result))
        if not args.json:
            sys.stdout.write(render(sym, result, links + ["Note: " + n for n in notes]))
            sys.stdout.write("\n")
    if args.json:
        print(json.dumps(results, indent=2))
    if args.metrics and rows:
        existing = {}
        if os.path.isfile(args.metrics):
            with open(args.metrics, encoding="utf-8") as fh:
                existing = {r["symbol"]: r for r in json.load(fh).get("companies", [])}
        for r in rows:
            existing[r["symbol"]] = r
        folder = os.path.dirname(args.metrics)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(args.metrics, "w", encoding="utf-8") as fh:
            json.dump({"as_of": today.isoformat(), "currency": "INR, Rs crore",
                       "companies": sorted(existing.values(), key=lambda r: r["symbol"])}, fh, indent=2)
            fh.write("\n")
        if not args.json:
            print("wrote %s (%d companies)" % (args.metrics, len(existing)))
    return 0 if results and not failed else (1 if results else 2)


if __name__ == "__main__":
    sys.exit(main())
