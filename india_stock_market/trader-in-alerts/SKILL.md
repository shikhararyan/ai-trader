---
name: trader-in-alerts
description: >-
  Price Alerts for NSE and BSE stocks. Rings when a price, a stop, the flatten
  time or the opening bell hits. Turns the trade plan into three alerts in one
  go (the stop, the target and "flat by 15:10"), plus above / below / stop /
  target levels, percent moves from the previous close, any time of day, and
  the 09:15 IST opening bell, each ringing once so you are not spammed. Knows
  NSE hours (09:15 to 15:30 IST, Monday to Friday) with the exchange holidays,
  works out IST itself, fetches free delayed quotes from Yahoo Finance one
  symbol at a time, and writes trader-in/prices.json for sizing and the risk
  check. Use when the user says "alert me when", "tell me if RELIANCE hits",
  "watch my stop", "watch my trade", "remind me to close by 3:10", "is the
  market open", "when does the market open", "get me a price", or right after
  /trader-in-exit writes a plan.
argument-hint: "[SYMBOL] [price]"
---

# trader-in-alerts

Price Alerts watches the numbers so the user does not have to stare at a
chart. An alert is information, not an order: when a stop alert rings,
nothing is sold by this skill. If the user placed a stop-loss order and a
target order at the broker, those do the work (and regular orders are not
OCO: when one fills, the other must be cancelled by the user); the alerts tell
the user what happened and when it is time to be flat. This is education and
tooling, not financial advice.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).
All times are IST (UTC+5:30, no daylight saving). Type bare symbols (RELIANCE,
M&M): the tool adds `.NS` and escapes the `&`. For BSE use `RELIANCE.BO`,
`--exchange BSE` or `"exchange": "BSE"` in `trader-in/config.json`.

```bash
python3 "${CLAUDE_SKILL_DIR}/alerts.py" clock                          # NSE open or closed, next open
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --from-plan                # stop, target, flat by from trader-in/plan.json
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --opening-bell             # rings at 09:15
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol HDFCBANK --stop 711.40
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol HDFCBANK --target 718.80
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --at 15:10 --label "flat by 15:10"
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol ITC --pct 3
python3 "${CLAUDE_SKILL_DIR}/alerts.py" check                          # exit 0 = something rang
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote RELIANCE --write         # -> trader-in/prices.json
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote --holdings --write       # portfolio + plan symbols
python3 "${CLAUDE_SKILL_DIR}/alerts.py" list
python3 "${CLAUDE_SKILL_DIR}/alerts.py" reset hdfcbank-plan-stop
```

`--now "2026-10-21 15:10"` pins the clock (IST); `--offline DIR` reads saved
quote files (`yahoo-<SYMBOL>.json`) instead of the network.

## What it reads and writes

| file | what |
| --- | --- |
| `trader-in/plan.json` | the trade from trader-in-exit, for `add --from-plan` |
| `trader-in/alerts.json` | the rules (`alerts.example.json` in this folder) |
| `trader-in/state/alerts.json` | which rules rang and when, so each rings once |
| `trader-in/prices.json` | the latest quotes, merged in, for trader-in-budget and trader-in-risk |
| `trader-in/portfolio.json` | the symbols held, for `quote --holdings` |
| `trader-in/holidays.json` | optional `{"YYYY-MM-DD": "name"}`, merged over the built-in NSE holiday list |

## Rule types

| type | rings when | rings again |
| --- | --- | --- |
| `above` / `target` | price at or above `price` | after `reset`, or on its own if `"rearm": true` and the price fell back |
| `below` / `stop` | price at or below `price` | same |
| `pct_move` | moved `pct` percent from the previous close (or `ref`), optional `direction` up or down | once per day at most |
| `time` | the IST clock passed `at` ("15:10") on a trading day | once per trading day |
| `opening_bell` | the NSE is open (from 09:15) | once per trading day |

A rule with `"date"` is watched on that IST date only; `--from-plan` rules
carry the plan's date, so yesterday's stop never rings today. The plan's
"flat by" alert is a `time` rule at the plan's `flat_by`, 15:10 by default:
brokers auto-square-off intraday (MIS) positions around 15:15 to 15:20 and may
charge for it, so the alert rings with time to close by hand. NSE has no early
closes, so there is no early-close shift.

## Quotes

- Yahoo Finance is the only source:
  `query2.finance.yahoo.com/v8/finance/chart/<SYMBOL>.NS`, an unofficial free
  JSON endpoint, one request per symbol, half a second apart. On a 429 it
  waits and tries once more; on a 429 or a 5xx after that it tries the
  `query1` host. It identifies itself as `trader-in-skill/1.0`. Stooq is not
  used: it has no Indian stocks.
- Free quotes are unofficial, delayed and can lag. They are fine for alerts
  and for checking a size, not for timing an order. The broker's price is the
  one that fills. Each price in `trader-in/prices.json` keeps its quote time,
  and trader-in-risk only uses one under 15 minutes old.
- If Yahoo is down, read the price from the broker connector (for example the
  Zerodha Kite quote tool) and write it into `trader-in/prices.json` as
  `{"as_of": "...Z", "prices": {"HDFCBANK": 706.95}}`.

## The NSE clock

Regular session 09:15 to 15:30 IST, Monday to Friday (pre-open 09:00 to
09:15). Closed on weekends and on the exchange holidays below. Muhurat trading
(a short evening session on Diwali) is a special session and is treated as
closed here.

- 2026 (the full equity-segment list this pack was written with): Jan 26,
  Mar 3, Mar 26, Mar 31, Apr 3 (Good Friday), Apr 14, May 1, May 28, Jun 26,
  Sep 14, Oct 2, Oct 20 (Dussehra), Nov 10, Nov 24, Dec 25. (Diwali Laxmi Pujan
  on Nov 8 is a Sunday: muhurat session only.)
- 2027: only the fixed-date weekday holidays are built in (Jan 26, Apr 14).
  The rest of 2027 must come from the NSE holiday circular: put the dates in
  `trader-in/holidays.json`. The tool says when a year is not fully known.

Check this list against the NSE circular every year: dates move and NSE can
change them. India has no daylight saving time, so the clock is a fixed
UTC+5:30 offset and ignores the computer's own zone.

## Steps

1. Right after trader-in-exit writes the plan, run `add --from-plan`.
   Confirm the three alerts back to the user: the stop, the target and the
   flat-by time.
2. Run `check` while the trade is open: every few minutes from a Claude
   scheduled task or `/loop`. Each run fetches only the symbols in today's
   rules and rings each alert once. A check reads the latest delayed quote;
   it is not a live feed, and a price can pass a level between two checks.
3. Tell the user what rang in one line each. A stop or target alert means a
   stop-loss or target order may have filled: check `get_positions` and the
   order book, record the fill with trader-in-broker, and cancel the other
   leg yourself if it is still open (regular orders are not OCO). "Flat by
   15:10" means close anything still open: trader-in-broker `flatten`, then
   trader-in-risk, then the user's yes. Never act for them.

## Example: HDFCBANK, Wednesday 2026-10-21

The tests use the real HDFCBANK bars for the day. The opening-range breakout
triggered at 9:35 AM at Rs 715.10 (bar 3); trader-in-exit set the stop at
Rs 711.40, the target at Rs 718.80 and flat by 15:10. `add --from-plan` writes
`hdfcbank-plan-stop`, `hdfcbank-plan-target` and `hdfcbank-flat-by` for that
day. With the price between the stop and the target, a `check` reads:

```
NSE OPEN (2026-10-21 09:17 IST, regular session).
Nothing hit. 4 rule(s) watched today, HDFCBANK Rs 716.00.
```

(The Rs 716.00 is an illustrative price: the real close that day, Rs 706.95,
was below the stop, and a check run on the real quote rings it.) At 3:10 PM:

```
ALERT Flat by 15:10: it is 15:10 IST (set for 15:10), the market closes at 15:30. If HDFCBANK is still open,
close it: /trader-in-broker (ticket.py flatten --symbol HDFCBANK) builds the sell ticket, then /trader-in-risk
and your yes. Brokers auto-square-off intraday (MIS) positions around 15:15-15:20 and may charge for it.
```

It rings once. The next morning the plan's three alerts are no longer
watched; with `add --opening-bell`, the bell rings at 09:15.

## Rules

- An alert is a fact about a price or the clock. Say it as a fact.
- Never present a quote as live. Free quotes are delayed and unofficial.
- Confirm every new rule back to the user: symbol, type, level, day.
- Stocks can hit a circuit limit and stop trading: an alert cannot tell you
  that, and a stop order may not fill. The free data does not show it.

## What it never does

It never places, cancels or changes an order, never claims a quote is
live, and never predicts where a price is going.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-in-broker, and only when all three hold: trader-in-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- Cash-equity intraday (MIS) only, no F&O, options, leverage beyond the broker's MIS margin, or short selling
  unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
