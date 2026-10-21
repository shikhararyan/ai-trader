---
name: trader-in-news
description: >-
  News Monitor for Indian stocks (NSE / BSE). Tracks breaking news on every
  stock you watch and flags what moves it: Yahoo Finance headlines per .NS
  symbol, NSE (or BSE) corporate announcements (results, board-meeting
  outcomes, dividends, bonus, split, buyback, acquisitions, director changes,
  SEBI orders) and how far each stock is from yesterday's close. Shows only
  what is new since the last check, newest first, in IST, tags each item
  (earnings, analyst, deal, flow, capital, orders, promoter, halt,
  regulatory, macro...) and never repeats one. Use when the user says "any
  news on RELIANCE", "why is this moving", "what's the news on my watchlist",
  "morning briefing", "pre-market news", "monitor the news", "did anything
  break", "check the NSE announcements", "any corporate action", or after
  /trader-in-scanner finds setups.
argument-hint: "[symbols]"
---

# trader-in-news

A chart can look perfect and still be about to gap on a results date, a
circuit, a block deal or a SEBI order. Before a setup becomes a trade, this
skill reads the two feeds that carry those first, for every stock on the
watchlist, and tells you only what is new. It also prints how far each stock
has moved today, so a headline and a move sit side by side.

Tool in this folder (standard library Python, no keys):

```bash
python3 "${CLAUDE_SKILL_DIR}/news.py"                         # watchlist + plan + portfolio
python3 "${CLAUDE_SKILL_DIR}/news.py" --tickers RELIANCE TCS --hours 12
python3 "${CLAUDE_SKILL_DIR}/news.py" --no-filings --json
```

Symbols are bare NSE symbols (RELIANCE, TCS, M&M). The tool adds `.NS` (or
`.BO` with `--exchange BSE`) and escapes the `&` for you.

## What it reads and writes

| file / feed | what |
| --- | --- |
| `--tickers`, else `trader-in/watchlist.json` | the scanner's hits (trader-in-scanner) |
| `trader-in/plan.json` | the trade you are planning (trader-in-exit) |
| `trader-in/portfolio.json` | what you hold (trader-in-broker records fills there) |
| Yahoo Finance headline RSS | `https://feeds.finance.yahoo.com/rss/2.0/headline?s=TCS.NS&region=US&lang=en-US` |
| Yahoo Finance chart endpoint | the last price against yesterday's close (unofficial, can lag) |
| NSE corporate announcements | `https://www.nseindia.com/api/corporate-announcements?index=equities&symbol=TCS&from_date=..&to_date=..`; the tool visits nseindia.com first for cookies (best effort) and sends a browser-like User-Agent and a Referer |
| BSE corporate announcements | best effort fallback: needs the BSE scrip code, `"bse_codes": {"RELIANCE": "500325"}` in `trader-in/config.json` (or pass the code as the symbol) |
| `trader-in/state/news.json` | what has been shown (kept 30 days) |

These are unofficial web endpoints, not APIs with a contract. NSE answered on
2026-10-21 (even without cookies); BSE answered HTTP 403 to every request, so
the BSE parser is written from BSE's page field names and is **unverified
against a live answer**. When an exchange refuses, the tool prints one
`note:` line ("NSE announcements unavailable (HTTP 403 ...): showing headlines
and prices only"), stops asking that exchange for the rest of the run, and
keeps going. If you see that note, say so and send the user to
`https://www.nseindia.com/companies-listing/corporate-filings-announcements`;
never fill the gap from memory.

Yahoo's headline matching for `.NS` symbols is loose. On 2026-10-21 the TCS
feed mixed TCS news with global stories that merely mention TCS, and RELIANCE
and HDFCBANK returned no items at all. Treat an empty feed as "no Yahoo
headlines", not "no news": the exchange announcements are the primary source.

## The rules

- **Headlines are leads, not facts.** Before telling the user something
  happened, open the story or the announcement and read it. Quote the source and
  link it. Never summarise a paywalled story or a PDF you could not read: say so.
- **Announcements beat headlines.** If an exchange announcement and a headline
  disagree, the announcement is what the company told the exchange.
- **Say what it touches.** Every item lists the symbols it touches and its
  tags: earnings, analyst, legal, deal, flow (block / bulk deals, stake sales),
  capital (dividend, bonus, split, buyback, rights issue), orders (order wins),
  promoter (pledge, stake), people, risk, halt (circuits, ASM / GSM),
  regulatory (SEBI, RBI), macro. Announcements marked `!` carry a category
  that tends to move the price: outcome of a board meeting, financial results,
  an acquisition or amalgamation, a dividend, bonus, split or buyback, a
  change in directors or a resignation, a credit rating, an insolvency, a
  SEBI action, an order, a pledge.
- **MOVING** marks a stock 3 % or more from yesterday's close (`--move-pct`).
  A move with no headline is worth saying out loud too. NSE stocks have 2 / 5 / 10 / 20 %
  daily price bands: a stock at its band limit cannot move further, so say it.
- **No predictions.** Report what was published and how far the price is from
  yesterday's close. Never say what the stock will do next.

## Steps

1. Run the check: `python3 "${CLAUDE_SKILL_DIR}/news.py"`. Exit code 1 means
   nothing new. `--all` shows items already seen, `--json` gives everything
   machine readable, `--dry-run` leaves the state alone.
2. Read the items that matter: every `!` announcement, anything tagged earnings,
   halt, legal, regulatory, risk or promoter, and every MOVING symbol first.
3. Write a short brief, per symbol: what happened, the source and link, the
   move, and one line on why it matters to the setup (for example "results are
   tonight: an overnight gap can jump past any stop, and this trade is in and out
   before 15:10 anyway").
4. If a story changes the picture, say so before `/trader-in-entry` and
   `/trader-in-exit`: a results date inside the trade, a circuit, a block deal,
   a pledge. Never act on a headline alone.

During the session: `/loop 15m /trader-in-news`, or a scheduled task each
morning before the 09:15 open (the pre-open session starts at 09:00).

## Example: a real morning, Wed 2026-10-21

Checking TCS with the data saved in `tests/fixtures/trader-in-news/` (all real
files read on 2026-10-21, after the close) shows the NSE side of the story: on
Thu 2026-10-08 at 15:40 IST TCS filed "Outcome of Board Meeting" ("the financial
results for the period ended September 30, 2026"), then a "Dividend" announcement
(an interim dividend of Rs 12 per equity share, 15:42), both marked `!`, and a press
release headlined with Q2 (tag earnings). The same files give the price line:

```
TCS        Rs 2,529.00 +2.77% vs yesterday's close Rs 2,460.90 at 15:29 IST
INFY       Rs 1,168.00 +3.30% vs yesterday's close Rs 1,130.70 at 15:29 IST  MOVING
```

INFY is flagged MOVING (3.30 % is over the 3 % line); on the same day the
Infosys announcements in the fixture are routine ("Updates", newspaper
publications), so the honest brief is "INFY is up 3.3 % with no announcement
that explains it; the feeds show nothing, which is not proof there is nothing."
When a symbol has no news, say so rather than padding the brief.

## What it never does

- Never invents or embellishes a story, a quote or a number.
- Never trades on news, and never tells the user to buy or sell because of a
  headline.
- Never hammers a server: one request per feed per symbol, a pause between
  calls, one cookie warm-up per run, and it stops asking an exchange that refuses.

## Safety

Education and tooling, not financial advice. This skill only reads and
reports. Nothing places an order except `/trader-in-broker`, after
`/trader-in-risk` passes and the user types an explicit yes for that order.
