---
name: trader-in-scanner
description: >-
  Chart Scanner for Indian stocks (NSE / BSE). Scans thousands of charts for
  setups: opening-range breakouts, flags, oversold bounces. Builds the list of
  NSE equities from NSE's EQUITY_L.csv (or a Nifty 50 / 100 / 200 / 500 list),
  runs a pre-market scan of daily closes (20-day closing-high breakout, bull
  flag, reclaimed the 20-day average, oversold, oversold bounce) and an
  intraday opening-range breakout scan on 5-minute bars (09:15 IST open), then
  writes trader-in/watchlist.json for trader-in-news and trader-in-entry. Free
  Yahoo data (.NS symbols), bar by bar, times in IST. Use when the user says
  "scan the Indian market", "scan Nifty", "find me setups on NSE", "what is
  breaking out", "opening range breakouts", "scan for bull flags", "oversold
  stocks", "pre-market scan", "build my watchlist", "what should I look at
  today", or at the start of a trading day before /trader-in-news.
argument-hint: "[universe | daily | orb] [--at HH:MM]"
---

# trader-in-scanner

The Chart Scanner is the first step of an intraday trade in Indian equities.
It reads thousands of free charts and lists the ones that match a rule. That is
all it does. A scan is a list of charts that match a rule, not a list of stocks
to buy, and a setup on a chart is not a prediction. Most people who day trade
lose money; the scanner does not change that. It only saves you from flipping
through 2,300 charts by hand.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).
Symbols are bare NSE symbols (RELIANCE, TCS, M&M, BAJAJ-AUTO). The tool adds
`.NS` for Yahoo (`.BO` with `--exchange BSE` or `"exchange": "BSE"` in the
config) and escapes the `&` in URLs for you.

```bash
python3 "${CLAUDE_SKILL_DIR}/scan.py" universe                       # -> trader-in/universe.txt (all NSE EQ stocks)
python3 "${CLAUDE_SKILL_DIR}/scan.py" universe --index nifty500      # or a Nifty list
python3 "${CLAUDE_SKILL_DIR}/scan.py" daily                          # before the open -> trader-in/watchlist.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" daily --symbols RELIANCE,TCS,M\&M   # or --watchlist FILE, --limit 200
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb                            # after 09:35 IST -> trader-in/watchlist.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb --at 10:15                 # cut the clock at 10:15 IST
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb --watchlist trader-in/watchlist.json --json
```

Flags: `--min-price 50` (Rs) and `--min-volume` (daily 200,000 shares, orb 0),
`--min-value CRORE` (minimum price x volume in Rs crore, off by default),
`--or-minutes 15`, `--max-confirm 200` (orb stage 2), `--exchange NSE|BSE`,
`--now "2026-10-21 10:15"` (IST) to pin the clock, `--offline PATH` to read
saved files, `--no-write`, `--show N`, `--json`. `universe` also takes
`--index NAME` and `--include-be`. Exit code 0 when the scan found something,
1 when it found nothing or could not run (the reason is one plain line).

## What it reads and writes

| file | what |
| --- | --- |
| `trader-in/universe.txt` | written by `universe`: one `SYMBOL\|Name` a line, read by `daily` and `orb` |
| `trader-in/watchlist.json` | written by `daily` and `orb`: `mode`, `as_of`, `exchange`, `universe`, `scanned`, `failed`, `hits[]`. trader-in-news and trader-in-entry read `hits[].symbol` |
| `trader-in/config.json` | read by `orb` (and for the exchange): `no_entries_after` (default 14:45), `exchange` |
| `trader-in/holidays.json` | optional `{"YYYY-MM-DD": "name"}`, merged over the built-in NSE holiday table |

## The universe

`universe` downloads `EQUITY_L.csv` from nsearchives.nseindia.com (NSE's list
of every listed equity; columns SYMBOL, NAME OF COMPANY, SERIES, DATE OF
LISTING, ...) with a browser-like User-Agent and a Referer, and keeps a row
when, in this order:

1. SERIES is `EQ` (rolling settlement, intraday allowed). `BE` is the
   trade-to-trade segment: delivery only, no intraday, so it is out unless you
   pass `--include-be`. `BZ` and every other series are always out.
2. The symbol is plain: letters, digits, `&` and `-` (M&M, BAJAJ-AUTO).

On the file read 2026-10-21 this is 2,608 rows: 2,354 EQ, 224 BE, 30 BZ, so
2,354 stocks are kept. `--index nifty50 | nifty100 | nifty200 | nifty500 |
niftymidcap150 | niftysmallcap250` downloads that index's constituent list
(`ind_nifty500list.csv` and so on) instead, which is the sane universe for a
first week: the liquid names. NSE can block scripts; then the tool says so in
one line and you can download the CSV in a browser and run `universe --offline
DIR` (a folder holding `EQUITY_L.csv` and the `ind_*list.csv` files).

## The daily scan (before the open)

Yahoo's spark endpoint returns closes for 20 symbols a request, so 2,354
symbols take 118 requests (about a minute with the polite 0.3 s pause).
Liquidity comes from the spark meta: last price at least `--min-price` (Rs 50),
last session's volume at least `--min-volume` (200,000 shares), and optionally
price x volume of at least `--min-value` crore. Run it before the open or after
the close: during the session the volume is the day's so far, and today's daily
bar is left out until 15:30 IST.

The setups are computed from daily closes only (spark has no highs or lows):

| setup | the rule on closes |
| --- | --- |
| `breakout_20d` | the last close is above every close of the 20 sessions before it |
| `bull_flag` | up more than 10 % over the 10 sessions before the last 5, then the last 5 closes inside a 5 % range |
| `reclaim_ma20` | the close before was under its 20-day average, the last close is above it |
| `oversold` | RSI 14 (Wilder) under 30 |
| `oversold_bounce` | RSI 14 was under 30 yesterday and today closed up |

A closing-high breakout fires more often than an intraday-high one. Hits are
listed most traded first (price times volume). Holidays leave no daily bar
(Tue 2026-10-20, Dussehra, has none), which is fine: the rules count sessions.

## The opening-range breakout scan (during the session)

The regular session is 09:15 to 15:30 IST (pre-open 09:00 to 09:15), Monday to
Friday: 75 five-minute bars a day. The opening range is the first
`--or-minutes` (15) of the session: the 09:15, 09:20 and 09:25 bars. A hit is
the first completed 5-minute bar to CLOSE above the range high, at that bar's
close time (so the earliest possible hit is 09:35).

1. Stage 1, every symbol: spark closes of today's 5-minute bars, 20 a
   request. A chart goes on only if a completed bar after the range closed at
   or above the highest close of the range. That is a necessary condition
   (the range high is at least every range close), so no breakout is lost.
2. Stage 2, each candidate: the v8 chart with real highs and lows, one
   request each. Range high = the highest high of the range bars, range low =
   the lowest low. On a strong morning most charts are candidates, so stage 2
   checks at most `--max-confirm` (200) of them, the most traded first (price
   times volume so far), and prints PARTIAL with the count it skipped.
   `--max-confirm 0` checks them all.

A chart is usable only when every 5-minute bar from 09:15 to the cutoff is
there. Yahoo's Indian 5-minute data has gaps (a null bar here and there; on the
2026-10-21 fixture most charts miss the 15:20 bar), and a thin stock, a halt or
a circuit also leaves holes: such a chart is counted as unusable, not guessed at.
Null closes are dropped, a bar off the 5-minute grid (the live tick, like
10:49:45) is dropped, and a bar counts only once it is complete (start + 5
minutes). Before 09:35, on a weekend or an NSE holiday, after the close, or after
`no_entries_after` (default 14:45 IST: brokers square off intraday positions
around 15:15 to 15:20, so a late breakout has no room) it prints one plain line
and writes nothing.

## Calendar

Mon to Fri, minus the NSE trading holidays. The built-in table covers 2026 in
full and, for 2027, only the fixed-date ones (Republic Day, Ambedkar Jayanti,
Maharashtra Day). Muhurat trading (a short evening session on Diwali) is not a
normal session and is treated as closed. NSE has no early-close days. **The
table must be checked against the NSE holiday circular every year**; put the
rest of 2027 (Holi, Good Friday, Id, Diwali and so on) in
`trader-in/holidays.json` as `{"2027-03-22": "Holi"}` and it is merged on top.
A year with no list is treated as weekends-only, and the tool does not warn, so
check before relying on it.

## Data and limits

- Yahoo's chart and spark endpoints are free, unofficial and can lag. Bars are
  5-minute bars, bar by bar, never tick by tick. query2 first, query1 on a 429
  or 5xx, one retry after a 5-second wait on a 429.
- NSE's CSV downloads need a User-Agent and a Referer and may still be refused.
- Python from python.org on a Mac may lack root certificates; if every
  request fails the tool says "Python cannot verify HTTPS certificates": run
  the `Install Certificates.command` that ships with it, or set
  `SSL_CERT_FILE=/etc/ssl/cert.pem`.
- Symbols change: on 2026-10-21 Yahoo had no data for `ZOMATO.NS` (now ETERNAL)
  and `TATAMOTORS.NS` (split into separate companies). A symbol with no data is
  reported as failed, not hidden.
- Partial results are said as partial: "Fetched 2,201 of 2,354 charts (153
  failed or had no data)". Never round a partial scan up to "the whole market".
- Circuits: NSE stocks have 2 / 5 / 10 / 20 % daily bands. A stock stuck at its
  circuit shows as an unusable chart or a hit that cannot trade. This tool does
  not know the band; trader-in-risk checks it when a band is given.

## Steps

1. Once a week or so: `scan.py universe --index nifty500` (or no `--index` for
   everything).
2. Before the open: `scan.py daily`. Tell the user the counts (fetched,
   liquid, scanned, hits) and the top few by setup.
3. After 09:35 IST (10:15 is a common time): `scan.py orb`. Tell the user how
   many usable charts broke their range and when, and that a later hit is
   closer to the price now.
4. The user picks one chart. Hand it on: `/trader-in-news SYMBOL` (what is
   moving it), then `/trader-in-entry SYMBOL` (the entry bar by bar). Never
   pick for them.

## Example: a real session, Wed 2026-10-21

Replayed at 10:15 IST over 55 NSE tickers (the Nifty 50 plus a few others,
`tests/fixtures/trader-in-scanner/wall5m-2026-10-21.json.gz`, real Yahoo
charts):

```
python3 scan.py orb --offline wall5m-2026-10-21.json.gz --now "2026-10-21 10:15" --min-price 0
Fetched 54 of 55 charts (1 failed or had no data); 54 usable; 34 candidates, 34 confirmed with real highs and lows.
11 of 54 charts closed above their opening-range high by 10:15:
   09:35  ASIANPAINT      Rs 2,348.60  range 2,332.00 to 2,345.90  +0.12% over
  ...
   09:50  TECHM           Rs 1,814.50  range 1,792.60 to 1,811.80  +0.15% over
```

HDFCBANK's range is the 09:15 to 09:25 bars, high 713.05, low 709.75; the 09:30
bar closed at 715.10, 0.29 % over the high, at 09:35. The user picks one and
Claude hands it to `/trader-in-news HDFCBANK`, then `/trader-in-entry HDFCBANK`.
The failed chart is `ZOMATO.NS` (Yahoo: "No data found"). The pre-market scan
for that morning (closes through Mon Oct 19; Oct 20 was a holiday) on the 17
symbols in `daily-spark-2026-10-21.json` tags SBIN (reclaimed the 20-day
average) and YESBANK (oversold, RSI 20.4); after the close on Oct 21 INFY and
TCS are 20-day closing-high breakouts and IDEA and YESBANK oversold. These are
what the rules print on those charts, not suggestions.

## Rules

- Say what was scanned: how many symbols, how many charts came back, how many
  were usable, and the time of the data (IST).
- Say "matched a rule", never "a buy", "a winner" or "a good trade".
- Never print a P&L, a return or a profit figure.
- A hit is stale once the price has moved on. Re-run before acting on it.

## What it never does

It never places, sizes or checks an order, never says which stock to buy,
never calls data real time, and never promises that a setup works.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-in-broker, and only when all three hold: trader-in-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- Cash equity, intraday (MIS) only. No F&O, margin beyond MIS, or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
