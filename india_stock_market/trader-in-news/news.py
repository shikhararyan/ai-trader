#!/usr/bin/env python3
"""News monitor for trader-in-news (NSE / BSE stocks). Standard library only.

Watches headlines and exchange corporate announcements for the stocks you
watch or hold and prints only what is new since the last check, newest first,
with how far each stock has moved today and a flag on anything that touches
your symbols.

    python3 news.py                                  # watchlist + plan + portfolio symbols
    python3 news.py --tickers RELIANCE TCS M\\&M
    python3 news.py --tickers TCS --all --hours 72   # everything in the last 3 days, seen or not
    python3 news.py --no-filings                     # headlines only (--no-sec is the same)
    python3 news.py --no-moves                       # skip the price line per symbol

Your symbols, when --tickers is not given: every hit in trader-in/watchlist.json
(trader-in-scanner), the symbol in trader-in/plan.json (trader-in-exit) and the
positions in trader-in/portfolio.json. Symbols are bare NSE symbols (RELIANCE,
M&M); the tool adds .NS (or .BO with --exchange BSE / config "exchange").

Sources, one request each per symbol:
  - Yahoo Finance headline RSS for the .NS symbol:
    https://feeds.finance.yahoo.com/rss/2.0/headline?s=<SYMBOL>.NS&region=US&lang=en-US
    (Yahoo's matching is loose: the feed mixes company news with global
    stories that merely mention the name, and some large names return no
    items at all. The "touches" and "tags" columns help you sort it out.)
  - Exchange corporate announcements, which replace the US pack's SEC 8-K feed:
      NSE  https://www.nseindia.com/api/corporate-announcements?index=equities&symbol=<SYMBOL>&from_date=..&to_date=..
           needs a browser-like User-Agent and a Referer; the tool first visits the
           home page for cookies (best effort), then asks the API.
      BSE  https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w?...
           needs the BSE scrip code (config "bse_codes": {"RELIANCE": "500325"},
           or pass the code as the ticker) and a Referer. Best effort.
    Both are unofficial web APIs and may refuse scripts, change shape or lag.
    When they do, the tool says so in one "note:" line and keeps going with
    headlines and prices; it never invents a filing.
  - The move: Yahoo Finance's chart endpoint (unofficial, can lag), the last
    price against yesterday's close:
    https://query2.finance.yahoo.com/v8/finance/chart/<SYMBOL>.NS?range=1d&interval=5m

Times print in IST (UTC+5:30, no daylight saving). State: trader-in/state/news.json
remembers what you have seen (30 days), so an item shows once. Offline:
--offline DIR reads yahoo-<SYMBOL>.xml, chart-<SYMBOL>.json, nse-<SYMBOL>.json and
bse-<SYMBOL>.json from DIR (a symbol's non-letters become _: M&M -> M_M). The tests use it.

Headlines are leads, not facts: open the story before acting, and treat
nothing here as advice.
"""

import argparse
import datetime as _dt
import email.utils
import gzip
import hashlib
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

YAHOO = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=US&lang=en-US"
CHART = "https://%s.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=5m"
NSE_HOME = "https://www.nseindia.com/"
NSE_API = ("https://www.nseindia.com/api/corporate-announcements?index=equities&symbol=%s"
           "&from_date=%s&to_date=%s")
NSE_PAGE = "https://www.nseindia.com/companies-listing/corporate-filings-announcements"
BSE_HOME = "https://www.bseindia.com/"
BSE_API = ("https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w?pageno=1&strCat=-1"
           "&strPrevDate=%s&strScrip=%s&strSearch=P&strToDate=%s&strType=C&subcategory=-1")
BSE_ATTACH = "https://www.bseindia.com/xml-data/corpfiling/AttachLive/"
BROWSER_UA = "Mozilla/5.0 (compatible; trader-in-skill/1.0; +local)"
EXCHANGE_SUFFIX = {"NSE": ".NS", "BSE": ".BO"}
IST = _dt.timedelta(hours=5, minutes=30)   # fixed offset, no daylight saving
KEEP_DAYS = 30
MOVE_PCT = 3.0  # a stock this far from yesterday's close is flagged as moving
SSL_HINT = ("Python cannot verify HTTPS certificates on this machine (run the \"Install Certificates.command\" "
            "that ships with python.org Python, or set SSL_CERT_FILE=/etc/ssl/cert.pem)")

# Announcement categories (NSE "desc") that carry price-moving news: flagged with "!".
IMPORTANT_DESCS = (
    "outcome of board meeting", "financial result", "acquisition", "amalgamation", "scheme of arrangement",
    "insolvency", "bankruptcy", "change in director", "resignation", "change in management", "credit rating",
    "default", "fraud", "open offer", "delisting", "buy back", "buyback", "dividend", "bonus", "split",
    "fund raising", "preferential", "qip", "rights issue", "sale or disposal", "action(s) taken or orders passed",
    "award of order", "bagging", "receiving of order", "order", "pledge", "encumbrance",
)
KEYWORDS = [
    ("earnings", r"\bearnings\b|\bresults?\b|\bEPS\b|\bguidance\b|\bforecast\b|\bnet profit\b|\bQ[1-4]\b|\bquarterly\b"),
    ("analyst", r"\bupgrade[sd]?\b|\bdowngrade[sd]?\b|price target|target price|\bresults? upgrade\b|"
                r"\brating (?:upgrade|downgrade)\b|\bcredit rating\b|\bCRISIL\b|\bICRA\b|\boutperform\b|"
                r"\bunderperform\b|\bbrokerages?\b|\binitiates coverage\b"),
    ("legal", r"\blawsuit\b|\bsued\b|\bprobe\b|\binvestigation\b|\bantitrust\b|\bjudge\b|\bcourt\b|\bNCLT\b|"
              r"\bNCLAT\b|\btribunal\b|\bshow[- ]cause\b|\bED raid|\bincome tax\b"),
    ("deal", r"\bacqui(?:re|res|red|sition)\b|\bmerger\b|\bamalgamation\b|\bdemerger\b|\bbuyout\b|\btakeover\b|"
             r"\bopen offer\b|\bdeal\b"),
    ("flow", r"\bblock deals?\b|\bbulk deals?\b|\bstake sale\b|\bsells? stake\b|\bpicks? up stake\b|\bOFS\b"),
    ("capital", r"\bdividend\b|\bbuy-?back\b|\brepurchase\b|\bstock split\b|\bsplit\b|\bbonus\b|\brights issue\b|"
                r"\boffering\b|\bQIP\b|\bpreferential\b|\bIPO\b"),
    ("orders", r"\border wins?\b|\border book\b|\border inflow\b|"
               r"\b(?:wins?|bags?|secures?|receives?|lands?)\b[^.;]{0,50}\b(?:orders?|contracts?)\b|"
               r"\bletter of (?:award|intent)\b"),
    ("promoter", r"\bpromoter pledge[sd]?\b|\bpledge[sd]?\b|\bencumbrance\b|\bpromoter (?:stake|holding|selling)\b"),
    ("people", r"\bCEO\b|\bCFO\b|\bresign|\bsteps down\b|\bappoint|\bmanaging director\b|\bchairman\b|"
               r"\bchange in director"),
    ("risk", r"\brecall\b|\bbankrupt|\bdefault\b|\bdelist|\bhack|\bbreach\b|\boutage\b|\bfraud\b|\binsolvency\b|"
             r"\bpenalty\b"),
    ("halt", r"\bhalt(?:s|ed)?\b|\btrading (?:pause|suspen)|\b(?:upper|lower) circuit\b|\bcircuit (?:filter|limit)\b|"
             r"\bASM\b|\bGSM\b|\bunder surveillance\b"),
    ("regulatory", r"\bSEBI\b|\bRBI\b|\bCCI\b|\bUSFDA\b|\bFDA\b|\bapproval\b|\bapproves\b|\bclinical\b|\bFTC\b|\bDOJ\b"),
    ("macro", r"\bFed\b|\bFOMC\b|\bCPI\b|\binflation\b|\bjobs report\b|\bpayrolls\b|\btariffs?\b|\bfutures\b|"
              r"\bNifty\b|\bSensex\b|\bGift Nifty\b|\brepo rate\b|\bMPC\b|\bFIIs?\b|\bFPIs?\b|\bDIIs?\b|\bcrude\b|"
              r"\brupee\b|\bUnion Budget\b|\bGDP\b"),
]


class NewsError(Exception):
    pass


# ---------------------------------------------------------------- time

def to_ist(utc):
    """Aware or naive UTC -> naive IST wall-clock time."""
    if utc.tzinfo is not None:
        utc = utc.astimezone(_dt.timezone.utc)
    return utc.replace(tzinfo=None) + IST


def ist_to_aware_utc(naive_ist):
    return (naive_ist - IST).replace(tzinfo=_dt.timezone.utc)


# ---------------------------------------------------------------- inputs

def load_json(path):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return None


def bare(sym):
    """RELIANCE.NS -> RELIANCE; M&M stays; a BSE scrip code (500325) stays."""
    s = str(sym).strip().upper()
    for suf in (".NS", ".BO"):
        if s.endswith(suf):
            return s[:-len(suf)]
    return s


def watch_from_files(portfolio="trader-in/portfolio.json", watchlist="trader-in/watchlist.json",
                     plan="trader-in/plan.json"):
    """{symbol: name or None}: the scanner's hits, the planned trade and your holdings."""
    out = {}
    wl = load_json(watchlist) or {}
    for h in wl.get("hits", []):
        sym = h.get("symbol") or h.get("ticker")
        if sym:
            out[bare(sym)] = h.get("name")
    pl = load_json(plan) or {}
    if pl.get("symbol"):
        out.setdefault(bare(pl["symbol"]), pl.get("name"))
    pf = load_json(portfolio) or {}
    for p in pf.get("positions", []):
        sym = p.get("ticker") or p.get("symbol")
        if sym:
            out[bare(sym)] = p.get("name") or out.get(bare(sym))
    return out


def safe_name(sym):
    return re.sub(r"[^A-Z0-9-]", "_", sym.upper())


# ---------------------------------------------------------------- fetching

class Fetcher(object):
    def __init__(self, offline=None, pause=0.15):
        self.offline = offline
        self.pause = pause
        self._last = 0.0
        self.cookies = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))
        self._warm = set()

    def get(self, url, name, referer=None, accept=None, warm=None):
        """GET url (or the offline file `name`). `warm` is a home page to visit once for cookies."""
        if self.offline:
            path = os.path.join(self.offline, name)
            if not os.path.isfile(path):
                raise NewsError("offline: no file %s" % path)
            with open(path, "rb") as fh:
                return fh.read()
        if warm and warm not in self._warm:
            self._warm.add(warm)
            try:   # best effort: NSE sets its cookies on the home page and often answers it 403 anyway
                self._request(warm, None, None)
            except NewsError:
                pass
        return self._request(url, referer, accept)

    def _request(self, url, referer, accept):
        gap = time.time() - self._last
        if gap < self.pause:
            time.sleep(self.pause - gap)
        self._last = time.time()
        headers = {"User-Agent": BROWSER_UA, "Accept-Encoding": "gzip", "Accept-Language": "en-US,en;q=0.9"}
        if referer:
            headers["Referer"] = referer
        if accept:
            headers["Accept"] = accept
        req = urllib.request.Request(url, headers=headers)
        try:
            with self._opener.open(req, timeout=30) as resp:
                data = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                return data
        except urllib.error.HTTPError as exc:
            raise NewsError("HTTP %s for %s" % (exc.code, url.split("?")[0]))
        except urllib.error.URLError as exc:
            if "CERTIFICATE_VERIFY_FAILED" in str(exc.reason):
                raise NewsError(SSL_HINT)
            raise NewsError("could not reach %s: %s" % (url.split("?")[0], exc.reason))
        except (OSError, ValueError) as exc:
            raise NewsError("could not read %s: %s" % (url.split("?")[0], exc))


def yahoo_symbol(sym, suffix=".NS"):
    """RELIANCE -> RELIANCE.NS, URL-escaped (M&M -> M%26M.NS). Index symbols (^NSEI) and a symbol
    that already carries .NS / .BO are left as they are."""
    s = sym.strip().upper()
    if not (s.startswith("^") or s.endswith((".NS", ".BO"))):
        s += suffix
    return urllib.parse.quote(s, safe="^")


# ---------------------------------------------------------------- parsing

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _text(el, name):
    for c in el.iter():
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return ""


def parse_time(value):
    """RFC 822 (RSS) or ISO 8601 -> aware UTC datetime, or None."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        d = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        try:
            d = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=_dt.timezone.utc)
    return d.astimezone(_dt.timezone.utc)


def parse_rss(data, ticker):
    """Yahoo headline RSS -> items."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise NewsError("RSS for %s is not valid XML: %s" % (ticker, exc))
    out = []
    for it in root.iter("item"):
        title = _text(it, "title")
        link = _text(it, "link")
        guid = _text(it, "guid") or link
        out.append({"id": "rss:" + guid, "source": "Yahoo Finance", "kind": "headline",
                    "ticker": ticker, "title": title, "summary": _text(it, "description"),
                    "link": link, "time": parse_time(_text(it, "pubDate"))})
    return out


def _important(desc, summary=""):
    d = (desc or "").lower()
    return any(k in d for k in IMPORTANT_DESCS)


def _ist_text(value, fmts):
    """An exchange time such as '19-Oct-2026 11:30:07' (IST wall clock) -> aware UTC, or None."""
    value = (value or "").strip()
    for f in fmts:
        try:
            return ist_to_aware_utc(_dt.datetime.strptime(value, f))
        except ValueError:
            continue
    return None


def parse_nse_announcements(data, ticker):
    """NSE corporate-announcements JSON (a list) -> items. Times are IST wall clock."""
    try:
        doc = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
    except ValueError:
        raise NewsError("NSE did not answer with JSON for %s (probably a block page)" % ticker)
    if isinstance(doc, dict):   # some answers wrap the list
        doc = doc.get("data") or doc.get("rows") or []
    if not isinstance(doc, list):
        raise NewsError("NSE's announcement answer for %s is not the shape this tool knows" % ticker)
    out = []
    for row in doc:
        if not isinstance(row, dict):
            continue
        desc = (row.get("desc") or "").strip()
        company = (row.get("sm_name") or row.get("symbol") or ticker).strip()
        text = " ".join((row.get("attchmntText") or "").split())
        when = _ist_text(row.get("an_dt") or row.get("sort_date"), ("%d-%b-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"))
        out.append({"id": "nse:%s" % (row.get("seq_id") or row.get("an_dt") or text[:40]),
                    "source": "NSE announcement", "kind": "filing", "form": desc, "ticker": ticker,
                    "title": "%s announcement: %s" % (company, desc or "update"), "summary": text,
                    "items": [], "important": _important(desc),
                    "link": row.get("attchmntFile") or "", "time": when})
    return out


def parse_bse_announcements(data, ticker):
    """BSE AnnSubCategoryGetData JSON ({"Table": [...]}) -> items. UNVERIFIED against a live answer:
    BSE refused this tool's requests when it was written; the field names are the ones BSE's own
    web page uses. A different shape raises a NewsError rather than guessing."""
    try:
        doc = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
        rows = doc["Table"]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise NewsError("BSE did not answer with the announcement table for %s (probably a block page)" % ticker)
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        cat = (row.get("CATEGORYNAME") or row.get("SUBCATNAME") or "").strip()
        head = " ".join((row.get("HEADLINE") or row.get("NEWSSUB") or "").split())
        company = (row.get("SLONGNAME") or ticker).strip()
        att = row.get("ATTACHMENTNAME") or ""
        when = _ist_text(row.get("NEWS_DT") or row.get("DissemDT"),
                         ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"))
        out.append({"id": "bse:%s" % (row.get("NEWSID") or head[:40]), "source": "BSE announcement",
                    "kind": "filing", "form": cat, "ticker": ticker,
                    "title": "%s announcement: %s" % (company, cat or "update"), "summary": head,
                    "items": [], "important": _important(cat),
                    "link": (BSE_ATTACH + att) if att else "", "time": when})
    return out


def parse_chart(data, ticker):
    """Yahoo chart JSON -> {"ticker", "price", "prev_close", "pct", "time"} or raise."""
    try:
        doc = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
        meta = doc["chart"]["result"][0]["meta"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise NewsError("chart for %s is not usable" % ticker)
    price = meta.get("regularMarketPrice")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    if not price or not prev:
        raise NewsError("chart for %s has no price" % ticker)
    when = meta.get("regularMarketTime")
    return {"ticker": ticker, "price": round(float(price), 2), "prev_close": round(float(prev), 2),
            "pct": round((float(price) / float(prev) - 1) * 100, 2),
            "time": _dt.datetime.fromtimestamp(when, _dt.timezone.utc) if when else None}


def collect_moves(fetcher, watch, errors=None, suffix=".NS"):
    errors = [] if errors is None else errors
    out = []
    for t in sorted(watch):
        name = "chart-%s.json" % safe_name(t)
        try:
            try:
                data = fetcher.get(CHART % ("query2", yahoo_symbol(t, suffix)), name)
            except NewsError as exc:
                if fetcher.offline or not re.search(r"HTTP (429|5\d\d)", str(exc)):
                    raise
                data = fetcher.get(CHART % ("query1", yahoo_symbol(t, suffix)), name)
            out.append(parse_chart(data, t))
        except NewsError as exc:
            if not (fetcher.offline and "no file" in str(exc)):
                errors.append("price for %s: %s" % (t, exc))
    return out


def mention_patterns(watch):
    pats = {}
    for t, name in watch.items():
        e = re.escape(t)
        alts = [r"\(%s\)" % e, r"\$%s\b" % e, r"\b(?:NSE|BSE)\s*[:\-]\s*%s\b" % e]
        if len(t) >= 4 and t.isalpha():
            alts.append(r"\b%s\b" % e)     # RELIANCE, HDFCBANK; short symbols (ITC, LT, M&M) need a marker
        if name and len(name) >= 4:
            alts.append(r"\b%s\b" % re.escape(name).replace(r"\ ", r"[\s-]"))
        pats[t] = re.compile("|".join(alts))
    return pats


def tag(items, watch):
    """Which of your symbols each item touches, and why it matters."""
    pats = mention_patterns(watch)
    for it in items:
        hay = "%s %s" % (it["title"], it.get("summary") or "")
        touches = {it["ticker"]} if it["ticker"] in watch else set()
        for t, rx in pats.items():
            if rx.search(hay):
                touches.add(t)
        it["touches"] = sorted(touches)
        it["tags"] = [label for label, rx in KEYWORDS if re.search(rx, hay, re.I)]
        if it["kind"] == "filing" and re.search(r"financial result|outcome of board", it.get("form") or "", re.I) \
                and "earnings" not in it["tags"]:
            it["tags"].insert(0, "earnings")
    return items


def dedupe(items):
    """One item per story: same id, or same link, or same title the same day."""
    seen, out = {}, []
    for it in items:
        keys = [it["id"], it["link"],
                "%s|%s" % (re.sub(r"\W+", " ", it["title"].lower()).strip(),
                           it["time"].date() if it["time"] else "")]
        hit = next((seen[k] for k in keys if k and k in seen), None)
        if hit is not None:
            for t in it.get("touches", []):
                if t not in hit["touches"]:
                    hit["touches"].append(t)
            hit["touches"].sort()
            continue
        for k in keys:
            if k:
                seen[k] = it
        out.append(it)
    return out


def fingerprint(it):
    return hashlib.sha1(it["id"].encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- the check

def collect_headlines(fetcher, watch, errors, suffix=".NS"):
    items = []
    for t in sorted(watch):
        try:
            items += parse_rss(fetcher.get(YAHOO % yahoo_symbol(t, suffix), "yahoo-%s.xml" % safe_name(t)), t)
        except NewsError as exc:
            errors.append("headlines for %s: %s" % (t, exc))
    return items


def collect_announcements(fetcher, watch, now, hours, source="auto", bse_codes=None, errors=None):
    """Exchange announcements for each symbol. NSE first (BSE as a fallback when a scrip code is known,
    or alone with --source bse). The first refusal from an exchange is reported ONCE as a note and that
    exchange is skipped for the rest of the run."""
    errors = [] if errors is None else errors
    bse_codes = {bare(k): str(v) for k, v in (bse_codes or {}).items()}
    start = to_ist(now - _dt.timedelta(hours=hours)).date() - _dt.timedelta(days=1)
    end = to_ist(now).date() + _dt.timedelta(days=1)
    use_nse = source in ("auto", "nse")
    use_bse = source in ("auto", "bse")
    items = []
    for t in sorted(watch):
        got = False
        if use_nse and not t.isdigit():
            try:
                data = fetcher.get(NSE_API % (urllib.parse.quote(t, safe=""), start.strftime("%d-%m-%Y"),
                                              end.strftime("%d-%m-%Y")),
                                   "nse-%s.json" % safe_name(t), referer=NSE_HOME,
                                   accept="application/json, text/plain, */*", warm=NSE_HOME)
                items += parse_nse_announcements(data, t)
                got = True
            except NewsError as exc:
                if fetcher.offline and "no file" in str(exc):
                    pass
                else:
                    use_nse = False
                    errors.append("NSE announcements unavailable (%s): showing headlines and prices only. "
                                  "Read them at %s" % (exc, NSE_PAGE))
        code = t if t.isdigit() else bse_codes.get(t)
        if not got and use_bse and (code or fetcher.offline):
            try:
                data = fetcher.get(BSE_API % (start.strftime("%Y%m%d"), code or "", end.strftime("%Y%m%d")),
                                   "bse-%s.json" % safe_name(t), referer=BSE_HOME,
                                   accept="application/json, text/plain, */*")
                items += parse_bse_announcements(data, t)
            except NewsError as exc:
                if fetcher.offline and "no file" in str(exc):
                    pass
                else:
                    use_bse = False
                    errors.append("BSE announcements unavailable (%s): the BSE API is best effort and often "
                                  "refuses scripts" % exc)
    if source == "bse" and not any(t.isdigit() or t in bse_codes for t in watch) and not fetcher.offline:
        errors.append("BSE announcements need a scrip code: add \"bse_codes\": {\"RELIANCE\": \"500325\"} to "
                      "trader-in/config.json")
    return items


def select(items, state, now, hours=48, show_all=False):
    """Items within the window; only unseen ones unless show_all."""
    seen = state.setdefault("seen", {})
    cutoff = now - _dt.timedelta(hours=hours)
    ahead = now + _dt.timedelta(minutes=10)  # a pinned --now: nothing from after it
    out = []
    for it in items:
        if it["time"] is not None and (it["time"] < cutoff or it["time"] > ahead):
            continue
        fp = fingerprint(it)
        it["new"] = fp not in seen
        if it["new"] or show_all:
            out.append(it)
    out.sort(key=lambda i: (i["time"] or now), reverse=True)
    return out


def remember(items, state, now):
    seen = state.setdefault("seen", {})
    stamp = now.isoformat()
    for it in items:
        seen.setdefault(fingerprint(it), stamp)
    cutoff = (now - _dt.timedelta(days=KEEP_DAYS)).isoformat()
    state["seen"] = {k: v for k, v in seen.items() if v >= cutoff}
    state["last_check"] = stamp


def indian(x, decimals=2):
    """12345678.9 -> '1,23,45,678.90' (lakh / crore digit grouping)."""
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
    return ("-" if x < 0 else "") + whole + ("." + frac if frac else "")


def render_moves(moves, move_pct=MOVE_PCT):
    out = []
    for m in moves:
        flag = "MOVING" if abs(m["pct"]) >= move_pct else ""
        when = (" at %s IST" % to_ist(m["time"]).strftime("%H:%M")) if m.get("time") else ""
        out.append("%-10s Rs %s %+.2f%% vs yesterday's close Rs %s%s  %s" % (
            m["ticker"], indian(m["price"]), m["pct"], indian(m["prev_close"]), when, flag))
    return out


def render(items, errors, now, moves=None, move_pct=MOVE_PCT):
    out = render_moves(moves or [], move_pct)
    if out:
        out.append("")
    if not items:
        out.append("Nothing new.")
    for it in items:
        when = to_ist(it["time"]).strftime("%Y-%m-%d %H:%M IST") if it["time"] else "time unknown"
        mark = "!" if it.get("important") else " "
        who = ",".join(it["touches"]) or it["ticker"]
        out.append("%s %s  %-11s %-17s %s" % (mark, when, who, it["source"], it["title"]))
        extra = []
        if it["tags"]:
            extra.append("tags: " + ", ".join(it["tags"]))
        extra.append(it["link"])
        out.append("      " + "  ".join(extra))
        if it["kind"] == "filing" and it.get("summary"):
            out.append("      " + (it["summary"][:200] + ("..." if len(it["summary"]) > 200 else "")))
    for e in errors:
        out.append("note: %s" % e)
    out.append("Checked %s. Headlines are leads, not facts; open the story before acting. "
               "Not financial advice." % to_ist(now).strftime("%Y-%m-%d %H:%M IST"))
    return "\n".join(out) + "\n"


def _json_ready(items):
    out = []
    for it in items:
        d = dict(it)
        d["time"] = it["time"].isoformat() if it["time"] else None
        out.append(d)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--tickers", nargs="*", help="default: watchlist + plan + portfolio")
    ap.add_argument("--portfolio", default="trader-in/portfolio.json")
    ap.add_argument("--watchlist", default="trader-in/watchlist.json")
    ap.add_argument("--plan", default="trader-in/plan.json")
    ap.add_argument("--state", default="trader-in/state/news.json")
    ap.add_argument("--hours", type=float, default=48, help="ignore items older than this")
    ap.add_argument("--all", action="store_true", help="show seen items too")
    ap.add_argument("--source", choices=("auto", "nse", "bse"), default="auto",
                    help="exchange announcements: NSE first, BSE when a scrip code is known (auto)")
    ap.add_argument("--no-filings", "--no-sec", dest="no_filings", action="store_true",
                    help="headlines only (no exchange announcements)")
    ap.add_argument("--no-moves", action="store_true", help="skip the price line per symbol")
    ap.add_argument("--move-pct", type=float, default=MOVE_PCT, help="flag a move this big (percent)")
    ap.add_argument("--exchange", choices=("NSE", "BSE"), help="Yahoo suffix .NS / .BO (default: config, else NSE)")
    ap.add_argument("--config", default="trader-in/config.json")
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--now", help="ISO time (IST if no offset), for reproducible runs")
    ap.add_argument("--dry-run", action="store_true", help="do not update the state file")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.tickers:
        watch = {bare(t): None for t in args.tickers}
        known = watch_from_files(args.portfolio, args.watchlist, args.plan)
        watch.update({t: known[t] for t in watch if known.get(t)})
    else:
        watch = watch_from_files(args.portfolio, args.watchlist, args.plan)
    if not watch:
        print("news: no symbols. Pass --tickers, or run /trader-in-scanner first (it writes "
              "trader-in/watchlist.json).", file=sys.stderr)
        return 2
    if args.now:
        now = parse_time(args.now)
        if now is None:
            print("news: --now wants an ISO time like 2026-10-21T10:15:00+05:30", file=sys.stderr)
            return 2
        if not re.search(r"(Z|[+-]\d\d:?\d\d)$", args.now.strip()):   # no offset given: IST
            now = ist_to_aware_utc(now.replace(tzinfo=None))
    else:
        now = _dt.datetime.now(_dt.timezone.utc)
    cfg = load_json(args.config) or {}
    exch = (args.exchange or cfg.get("exchange") or "NSE").upper()
    suffix = EXCHANGE_SUFFIX.get(exch, ".NS")
    state = load_json(args.state) or {}
    errors = []
    fetcher = Fetcher(offline=args.offline)
    items = collect_headlines(fetcher, watch, errors, suffix)
    if not args.no_filings:
        items += collect_announcements(fetcher, watch, now, args.hours, args.source, cfg.get("bse_codes"), errors)
    items = dedupe(tag(items, watch))
    shown = select(items, state, now, hours=args.hours, show_all=args.all)
    moves = [] if args.no_moves else collect_moves(fetcher, watch, errors, suffix)
    if args.json:
        mv = [dict(m, time=m["time"].isoformat() if m.get("time") else None,
                   moving=abs(m["pct"]) >= args.move_pct) for m in moves]
        print(json.dumps({"checked": now.isoformat(), "moves": mv, "items": _json_ready(shown),
                          "notes": errors}, indent=2))
    else:
        sys.stdout.write(render(shown, errors, now, moves, args.move_pct))
    if not args.dry_run:
        remember(items, state, now)
        folder = os.path.dirname(args.state)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(args.state, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
            fh.write("\n")
    return 0 if any(i["new"] for i in shown) else 1


if __name__ == "__main__":
    sys.exit(main())
