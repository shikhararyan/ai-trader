---
name: trader-in-analyst
description: >-
  The Results Analyst for NSE/BSE stocks. Reads a company's quarterly results
  (sales, operating profit and margin, net profit, EPS) from the free
  screener.in public company page, with Yahoo Finance as a fallback, and sums
  up what changed: each quarter against the same quarter a year earlier (YoY)
  and the quarter before (QoQ), plus the trailing four quarters, in Rs crore
  with Indian digit grouping. Says plainly that this is HTML scraping of an
  unofficial source that can break or lag, and points to the NSE filing.
  Reads an earnings call transcript when you paste one. Use when the user says
  "how did Reliance's results look", "analyze the quarterly results", "what
  changed this quarter", "is revenue growing", "compare margins", "sum up the
  concall", "when does it report", or before trading a stock around its
  results.
argument-hint: "[symbols]"
---

# trader-in-analyst

Results move Indian stocks more than almost anything else on the calendar,
and the press release puts the best number first. This skill lines up the
reported quarters, works out growth and margins itself, and says plainly what
changed. For a day trader it answers two questions before a trade: what did
the last result say, and is the next one inside this trade?

Tool in this folder (standard library Python, no keys):

```bash
python3 "${CLAUDE_SKILL_DIR}/facts.py" --help
```

## Where the numbers come from, and how far to trust them

India has **no free official equivalent of SEC's XBRL company-facts API**.
NSE and BSE publish results as filings (XBRL/PDF per company, per quarter) and
their web APIs need browser cookies and block scripts. So this tool uses two
**unofficial** free sources:

1. **screener.in public company page**, e.g.
   `https://www.screener.in/company/RELIANCE/consolidated/`. The tool downloads
   the HTML and reads the "Quarterly Results" table with Python's
   `html.parser`: Sales (Revenue for banks), Operating Profit, Net Profit, EPS,
   and the top ratios. If there is no consolidated page it falls back to the
   standalone page (and says so). **Limits:** this is HTML scraping. The day
   Screener changes its markup, the parser stops finding the table; the tool
   then prints one plain line and tries Yahoo, it never guesses. Screener's
   figures are its own cleaned-up version of the filings (for example,
   "Operating Profit" is sales minus operating expenses, not a line in the
   filing), can lag a fresh result by hours or days, and the site's terms and
   rate limits apply (the tool asks for one page at a time, one second apart).
2. **Yahoo Finance fundamentals-timeseries** (JSON). Used when Screener fails
   or with `--source yahoo`. **Limits:** it skips whole quarters (a missing
   quarter means no QoQ/YoY and no trailing-four-quarters total for it), its
   "operating income" is defined differently from Screener's, net profit may be
   the attributable or the total figure, and some symbols report in USD (the
   tool refuses those rather than convert).

Both are cross-checks of each other, not the truth. **The truth is the
company's filing on NSE/BSE** (nseindia.com > Companies listing > Corporate
filings > Financial results). When a number matters to a trade, open the
filing. Never present the table as audited or official.

## What it reads and writes

- Reads the pages above (or `--offline DIR` with saved copies:
  `screener-<SYMBOL>-consolidated.html`, `screener-<SYMBOL>-standalone.html`,
  `yahoo-<SYMBOL>.json`).
- Writes `trader-in/metrics.json` with `--metrics`: one row per company
  (trailing four-quarter sales, net profit and EPS, latest margins and growth),
  for your notes or a spreadsheet. `metrics.example.json` in this folder was
  made by running the tool on saved real pages for RELIANCE, TCS and HDFCBANK
  on 2026-10-21 (page excerpts are in `tests/fixtures/trader-in-analyst/`).
- Earnings calls (concalls): the tool does not fetch transcripts. If the user
  pastes one (or the company's investor page has it), read it and sum up what
  management said changed: guidance, margins, demand, anything they declined
  to answer.
- The next results date is not in this data. NSE's corporate-filings board
  shows board-meeting dates; look in `/trader-in-news` headlines or the
  company's investor page, and say where it came from.

## The rules

- **Filed numbers first, and say the source.** Every answer says "from
  screener.in (HTML)" or "from Yahoo", and names the basis, consolidated or
  standalone. Use the results press release for context (guidance, segment
  colour).
- **Compare like with like.** Growth is against the same quarter a year
  earlier (YoY). Quarter-on-quarter is shown too, but many businesses are
  seasonal (festive demand, monsoon, year-end), so lead with YoY.
- **Fiscal labels assume April-March.** Q1 FY27 = quarter ended June 2026.
  A company with a different year end (a few have) gets the wrong label.
- **Growth off a loss is not a percentage.** If the year-ago base is zero or
  negative, the tool shows "-" and says so instead of a misleading number.
- **Say when the data lags.** If the newest quarter is more than about 135
  days old, the tool prints a NOTE: newer results are probably filed, check NSE.
- **Flag one-offs.** When net profit is above operating profit, income outside
  the business (other income, investment gains, tax items, exceptional items)
  is inside it. The tool says so; read the filing before calling it growth.
- **Banks and NBFCs** report Revenue and Financing Profit. The tool shows no
  operating margin for them and warns not to compare their margins with
  other companies. It does not read bank-specific numbers (NIM, GNPA) beyond
  what is in the page's table.
- **Prices in the ratios are page-load values**, not a quote. Use
  `/trader-in-scanner` or `/trader-in-entry` for the live price.

## Steps

1. Run it for the companies in question (or the symbols on
   `trader-in/watchlist.json`):

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/facts.py" RELIANCE
   python3 "${CLAUDE_SKILL_DIR}/facts.py" RELIANCE TCS INFY --metrics trader-in/metrics.json
   ```

   `--quarters 8` shows two years, `--json` everything machine-readable,
   `--standalone` prefers the standalone statement, `--source yahoo` skips
   Screener. Symbols are NSE symbols (RELIANCE, M&M, BAJAJ-AUTO).
2. Open the filing or the press release when the numbers need context, and
   read it. If the tool failed or printed a NOTE, do this first.
3. Write the summary: one line on the quarter (sales, EPS, growth), one on
   margins, one on anything unusual (a one-off, a bank, data that lags, a
   Yahoo gap), the source and basis, and the links. Plain words, real
   numbers, no adjectives the numbers do not support.
4. If the next result falls inside the planned trade (results come after the
   close or before the open, so an intraday trade usually avoids them, but an
   announcement can land during market hours), say it before `/trader-in-exit`
   sets the stop: a stop does not protect against a gap.

## Example (run on saved real pages, 2026-10-21)

`facts.py RELIANCE`: quarter ending 2026-06-30 (Q1 FY27), sales Rs 3,09,468
Cr (+27.0% against a year earlier, +5.2% on the quarter before), net profit
Rs 23,196 Cr (-24.6% YoY), EPS Rs 15.48 (-22.4% YoY), operating margin 15.4%.
The summary would add what the page cannot say: why net profit fell while
sales rose (read the filing: exceptional items in the year-ago quarter?), and
that the last four quarters' sales add up to Rs 11,23,055 Cr. That is a
reading of one page on one day, not a view on the stock.

## What it never does

- Never says a stock is cheap, expensive, a buy or a sell. It reports what the
  sources show.
- Never invents a number the sources do not have, converts currencies, or
  estimates a missing quarter.
- Never claims the data is official, complete or current.
- Never logs in to Screener or any site, and never hits a source faster than
  one request a second.

## Safety

Education and tooling, not financial advice. This skill only reads public
web pages. Nothing places an order except `/trader-in-broker`, after
`/trader-in-risk` passes and the user types an explicit yes for that order.
