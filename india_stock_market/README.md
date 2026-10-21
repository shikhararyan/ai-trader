# The Day Trader skill, India edition

11 Claude skills for day trading Indian stocks on NSE and BSE: scan charts, track news and exchange announcements, time every entry and exit, and replay every outcome before you risk a rupee.

Built on the logic and scripts of the US day-trader pack in this repo, and adapted for India: IST clock (09:15 to 15:30), the NSE holiday calendar, `.NS` / `.BO` symbols, NSE universe lists, rupees with lakh/crore grouping, the 0.05 tick, Indian intraday costs (brokerage, STT, exchange, SEBI, GST, stamp), MIS auto square-off, circuit bands and Zerodha / Dhan order tickets.

Free, MIT, no signup, no API key. Plain standard-library Python (3.8+) reading free public data: Yahoo Finance charts, NSE archives and announcements, Screener.in results pages.

## Install

As a plugin, in Claude Code:

```
/plugin marketplace add shikhararyan/ai-trader
/plugin install trader-in-skill@ai-trader
```

Or copy the folders for plain `/trader-in-scanner` style commands:

```bash
git clone https://github.com/shikhararyan/ai-trader.git
cp -r ai-trader/india_stock_market/trader-in-* ~/.claude/skills/
```

State lives in a `trader-in/` folder in your project (not `trader/`), so it never collides with the US pack.

## The eleven

| command | job | US skill it comes from |
| --- | --- | --- |
| `/trader-in-scanner` | Scans the NSE universe (or a Nifty index) for opening-range breakouts, flags, oversold bounces | trader-scanner |
| `/trader-in-news` | Yahoo headlines plus NSE corporate announcements for your watchlist, tagged (results, dividend, bonus, buyback, block deal, SEBI, orders, promoter...) | trader-news |
| `/trader-in-entry` | Watches a setup bar by bar; window 09:30 to 14:45 IST | trader-entry |
| `/trader-in-exit` | Stop, target and flat-by 15:10, with reward:risk gross and net of costs | trader-exit |
| `/trader-in-timemachine` | 10,000 replays plus every past firing of the setup, scored gross and net of Indian costs | trader-timemachine |
| `/trader-in-risk` | PASS / BLOCK: max loss, daily loss, MIS-only, circuit bands, margin, net reward:risk | trader-risk |
| `/trader-in-budget` | Sizes whole shares to your rupee max loss, with the full cost breakdown | trader-budget |
| `/trader-in-broker` | Order tickets for Zerodha (Kite MCP) or Dhan. Dry run by default, never without your yes | trader-broker |
| `/trader-in-alerts` | Rings on the stop, the target, the 09:15 open and the 15:10 flatten | trader-alerts |
| `/trader-in-analyst` | Quarterly results from Screener.in: sales, profit, EPS, YoY and QoQ | trader-analyst (SEC XBRL has no Indian twin) |
| `/trader-in-bigmoney` | NSE bulk and block deals and SEBI insider (PIT) disclosures | trader-pelosi |

Flow: `scanner -> news -> entry -> exit -> timemachine -> budget -> risk -> broker`, with alerts while a trade is open.

## The tools

```bash
python3 india_stock_market/trader-in-scanner/scan.py universe --index nifty500    # NSE lists
python3 india_stock_market/trader-in-scanner/scan.py orb --at 09:50                # opening-range breakouts
python3 india_stock_market/trader-in-news/news.py --tickers RELIANCE,TCS --hours 12
python3 india_stock_market/trader-in-entry/entry.py check RELIANCE --setup orb
python3 india_stock_market/trader-in-exit/exit.py plan --stop or-mid --target 1R --write
python3 india_stock_market/trader-in-timemachine/timemachine.py run --write
python3 india_stock_market/trader-in-budget/size.py --write
python3 india_stock_market/trader-in-risk/check.py
python3 india_stock_market/trader-in-broker/ticket.py show
python3 india_stock_market/trader-in-alerts/alerts.py add --from-plan
python3 india_stock_market/trader-in-analyst/facts.py TCS
python3 india_stock_market/trader-in-bigmoney/bigmoney.py bulk
```

Tests run offline on saved fixtures (most are real Yahoo / NSE / Screener data fetched 2026-10-21; a few are labelled synthetic in the test files):

```bash
cd india_stock_market && python3 -m unittest discover -s tests -v
```

If Python on macOS fails with `CERTIFICATE_VERIFY_FAILED`, run with `SSL_CERT_FILE=/etc/ssl/cert.pem`.

## What differs from the US pack

- Sessions 09:15 to 15:30 IST, opening range 09:15 to 09:30, entries until 14:45, flat by 15:10 (brokers square off MIS around 15:15 to 15:20). Yahoo often has no price for the last few bars, so replays end by 15:15.
- No pattern-day-trader rule in India. It is replaced by an intraday (MIS) only rule; cash equity only, F&O blocked unless you turn it on.
- Kite has no paper account. `paper: true` means a dry run: the ticket is shown and nothing is sent. Kite bracket orders are gone, so an entry, a stop-loss order and a target order are separate and not OCO: you cancel the other leg.
- NSE holidays are embedded for 2026 and only the fixed-date ones for 2027. Check the NSE circular and put the rest in `trader-in/holidays.json`.

## Fine print

**Not financial advice.** This is software that reads public data and does arithmetic. It is not a SEBI-registered advisor. Most retail intraday traders lose money (SEBI's own studies say so). You can lose money; decide for yourself or talk to a registered adviser.

**No trade goes through until you say yes.** Only `/trader-in-broker` can lead to an order, only after `/trader-in-risk` passes that exact order and you type yes for it. Set your broker connector to "Needs approval", never "Always allow".

**The data is free and unofficial.** Yahoo, NSE and Screener endpoints can lag, change, block you or return gaps (some NSE stocks have no Yahoo data at all). The BSE announcement parser is unverified against a live answer and the Dhan field mapping and Kite tool names are untested against live connectors. Cost rates are 2026 defaults, not checked against your contract note.

**The Time Machine is a simulation, not a prediction.**

**Bulk, block and insider filings are public disclosures, not inside information.**

**Taxes.** Intraday equity gains are speculative business income taxed at your slab rate; delivery STCG is 20% and LTCG 12.5% above Rs 1.25 lakh (as of Budget 2024). Check with a chartered accountant.

MIT.
