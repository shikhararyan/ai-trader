---
name: trader-in-bigmoney
description: >-
  The Big-Money Tracker for NSE stocks. Reads the public disclosures of large
  players: NSE bulk and block deals (end-of-day static files, with a snapshot
  API backup) and SEBI PIT insider/promoter trade disclosures (NSE's
  corporate insider disclosures API, best effort). Shows who bought or sold,
  how many shares, at what price and for how many Rs crore, flags matched
  crosses and same-client round trips, separates real market purchases and
  sales from gifts, pledges and off-market transfers, and alerts once per new
  deal. Always says these are public disclosures, not inside information.
  Use when the user says "bulk deals", "block deals", "who is buying X",
  "promoter buying", "insider trades", "FII or fund buying", "any big
  deals today", "did the promoter sell", or "run the big money skill".
argument-hint: "[symbol] [bulk|block|insider|index]"
---

# trader-in-bigmoney

Large traders have to be disclosed. NSE publishes every **bulk deal** and
**block deal** after the close, and every promoter, director and key
managerial person has to disclose their own trades under SEBI's insider
trading rules. This skill reads those public disclosures, lays them out in
plain rows, and notices what is new.

It is fast. It is not early, and it is not inside information. Say that every time.

- **Bulk deal:** a trade in one scrip in which the quantity is more than
  **0.5% of the company's listed equity shares** in a day (for example one
  buyer taking 0.7%, or many trades adding up). The broker reports it and the
  exchange publishes it after the close.
- **Block deal:** a large negotiated trade done in a special window of the
  exchange, above a minimum size the exchanges set (check the current NSE
  circular for the number; it has been revised before).
- **SEBI PIT disclosure:** under SEBI's **Prohibition of Insider Trading
  (PIT) Regulations, 2015**, promoters, directors, key managerial personnel
  and "designated persons" (and their immediate relatives) must disclose a
  trade once the traded value passes **Rs 10 lakh in a calendar quarter**,
  within two trading days; the company then tells the exchange within two more
  trading days. So a PIT row can appear days after the trade.

None of this is a signal by itself. Bulk and block deals are often a fund
rebalancing, a market maker, a promoter selling to a fund, or one party
matched with another at the same price. Insider rows are often gifts,
pledges, or off-market transfers. This skill says which is which when the
data says so, and says when it cannot tell.

Tool in this folder (standard library Python, no keys):

```bash
python3 "${CLAUDE_SKILL_DIR}/bigmoney.py" --help
```

## What it reads and writes

| source | what | how reliable |
| --- | --- | --- |
| `https://nsearchives.nseindia.com/content/equities/bulk.csv` | bulk deals, **latest session only** | static file, works; read 2026-10-21 |
| `.../block.csv` | block deals, latest session; usually the single line "NO RECORDS" | static file, works |
| `https://www.nseindia.com/api/snapshot-capital-market-largedeal` | bulk + block + short deals; holds the most recent block deals even when block.csv is empty | API, worked on 2026-10-21, may block scripts |
| `https://www.nseindia.com/api/corporates-pit?index=equities&symbol=X&from_date=..&to_date=..` | SEBI PIT insider/promoter rows | API, worked on 2026-10-21 but **its newest rows stopped at 2026-05 that day**, so it can lag or be partial |
| `https://www.nseindia.com/api/historical/bulk-deals` and `block-deals` | history for `--from/--to` | **answered 503 to scripts on 2026-10-21**; the code layout is unverified |

NSE's `/api/` endpoints are unofficial for scripts: they can demand cookies
(the tool visits the NSE homepage first for them and carries them on), block
scripts, change shape or time out. When anything fails the tool prints one
plain line saying which source failed and carries on with the rest. It does
not retry in a loop and it does not pretend a failed source was empty.

- Writes `trader-in/state/bigmoney.json` (the deals already shown, so `new`
  alerts once). The static files only hold the latest session, so running
  `new` after each close builds your own history; NSE's website (Bulk & Block
  Deals report page) has older days to download in a browser.
- Reads `trader-in/portfolio.json` and `trader-in/watchlist.json` (if they
  exist) to mark deals in stocks you hold or watch.

## The rules

- **Say what it is.** "This is a public disclosure filed after the close (or
  days after the trade). It says what a party did, not what anyone will do."
- **Quote the exchange's row, not a tracker.** Every row is NSE's own data;
  say which source (static file, snapshot, PIT API) and its date.
- **Bulk deals need context.** Buyer and seller in the same stock at the
  same price and size is usually a cross between two parties. The same client
  on both sides is usually intraday or arbitrage. The tool flags both as
  "likely"; it cannot prove intent.
- **Insider rows: market trades only count as a view.** Market purchase or
  sale by a promoter or director is a directional trade. A gift, a pledge
  creation or revocation, an off-market transfer, an ESOP exercise or a
  derivative is not, and the summary leaves them out and counts them
  separately. Look at the stake before and after (percent), the category
  (Promoter, Promoter Group, Director, KMP, Immediate relative, Other) and the
  lag between the trade and the filing (over 7 days is flagged LATE).
- **Amounts are as filed**, in shares and in Rs (shown in lakh and crore with
  Indian grouping). Values for bulk/block are quantity times the weighted
  average price NSE lists.
- **Dates:** every date is the trade date or the filing date as the source
  gives it, in IST. Never present a filing date as the trade date.

## Step 1: the day in one screen

```bash
python3 "${CLAUDE_SKILL_DIR}/bigmoney.py" index
```

Row counts, the biggest names by traded value (buy + sell), and any that
are in your portfolio or watchlist.

## Step 2: bulk and block deals

```bash
python3 "${CLAUDE_SKILL_DIR}/bigmoney.py" bulk
python3 "${CLAUDE_SKILL_DIR}/bigmoney.py" bulk --symbol RELIANCE --min-value-cr 5
python3 "${CLAUDE_SKILL_DIR}/bigmoney.py" block --json
python3 "${CLAUDE_SKILL_DIR}/bigmoney.py" bulk --from 01-10-2026 --to 20-10-2026   # history: usually unreachable
```

`--side buy|sell`, `--min-qty N`, `--limit N` narrow it. `--from/--to` tries
NSE's historical report and falls back to the latest session with a note.

## Step 3: insiders and promoters for one stock

```bash
python3 "${CLAUDE_SKILL_DIR}/bigmoney.py" insider --symbol RELIANCE --days 180
python3 "${CLAUDE_SKILL_DIR}/bigmoney.py" insider --symbol SBIN --market-only
```

Newest first: who (category), buy or sell, mode, shares, value, stake before
and after, trade dates, filing date and the lag. The summary counts market
purchases and sales in rupees, by category. If the newest row is more than
ten days old the tool says so: the API may lag, so check the company's
announcements on nseindia.com before saying nothing happened. A promoter
market buy after a fall, or several directors buying together, is a reason
to look at the chart and the results (`/trader-in-analyst`), not a reason to buy.

## Step 4: watch for new deals

```bash
python3 "${CLAUDE_SKILL_DIR}/bigmoney.py" new --only-watch
```

Shows deals not seen at the last check and records them. Exit code 1 means
nothing new. Bulk and block files update after the close, so once an evening
is plenty (`/loop` or a scheduled task).

## Example (illustrative; real rows are in the saved fixtures)

On 2026-10-19 NSE's bulk file held 126 rows. The biggest line was a trading
firm selling about 20.8 crore shares of PC Jeweller at Rs 18.01 (Rs 375 Cr)
and buying about 20.4 crore at Rs 18.04 in the same session: the tool marks
that "same client bought and sold: likely intraday or arbitrage, not a view".
The only block deal it could find (dated 2026-10-15) was two foreign banks on
opposite sides of 53,37,584 Eternal shares at Rs 316: "matched, likely a
cross". Then: "These are public disclosures filed after the close. They say
what two parties did, not what the stock will do."

If the user wants to act on one, it goes the long way: a disclosure is a
reason to look at a chart, not a setup. `/trader-in-scanner` and
`/trader-in-entry` decide if there is a trade today; then cash equity only,
intraday, sized by `/trader-in-budget`, checked by `/trader-in-risk`, placed
by `/trader-in-broker` only after their yes.

## What it never does

- Never says or implies a buyer or seller has inside information, or that
  copying a fund or a promoter beats the market. No return claims.
- Never treats a gift, a pledge or an off-market transfer as a buy or sell signal.
- Never presents a "likely cross" or "likely arbitrage" flag as fact.
- Never logs in anywhere, solves a bot check, or hammers NSE: one request
  per source per run, and it stops when it is refused.
- Never places an order.

## Safety

- Education and tooling, not financial advice. Nothing in this pack is a
  recommendation to buy or sell anything.
- Paper (dry run) by default (`"paper": true` in `trader-in/config.json`).
- Nothing places an order except `/trader-in-broker`, and only after
  `/trader-in-risk` passes AND the user types an explicit yes for that order
  in the chat AND the broker's order tool is set to "Needs approval" in
  Claude so its own "Allow once / Deny" card appears too. Never "Always
  allow" an order tool.
- Day trades (MIS) in cash equity only; no F&O unless the config allows it
  and the user confirms.
- Bulk, block and PIT data are PUBLIC disclosures, published after the
  close or days after the trade under SEBI's rules. This skill reads them
  fast; it has no inside information, and it says so.
