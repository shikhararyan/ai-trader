---
name: trader-in-risk
description: >-
  Risk Manager for Indian equities (NSE/BSE, intraday MIS). Checks every trade
  against your limits and stops anything over them, before it can reach the
  broker. For an intraday trade: product must be MIS (no overnight holding), a
  stop is required, the loss at the stop must fit your max loss per trade in
  rupees (measured from the worse of the plan's entry and a fresh price),
  reward:risk must meet your minimum both before and after Indian intraday
  costs, the day's total risk must fit your daily loss limit, no more than
  your trades per day, no new entries outside 09:20 to 14:45 IST or after your
  flat-by time or when the market is closed (weekend, NSE holiday, Muhurat
  evening), no entry or target within 1 % of a known circuit limit, and the
  margin must fit your cash. It also keeps the basics: blocked symbols, order
  size, position cap, cash buffer, short sales, futures and options,
  malformed orders, duplicates and a daily order limit. Getting out is never
  blocked by a day limit. Prints PASS or BLOCK with the reason and records the
  verdicts so trader-in-broker only shows an order that passed. Use when the
  user says "check my order", "is this safe", "risk check", "does this break
  my rules", "can I take this trade", "how much have I risked today", or
  before /trader-in-broker, always.
argument-hint: "[path to orders.json]"
---

# trader-in-risk

The Risk Manager is the gate between a proposal and the broker. Every order
written by trader-in-budget or trader-in-broker's flatten passes through it. A
BLOCK is final for that order: it does not go to the user for a yes, and it
does not go to the broker. Most people who day trade lose money. These limits
keep each loss and each day's losses small. They do not make a trade win.
Education and tooling, not financial advice.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/check.py"                           # trader-in/ files; writes trader-in/state/risk.json
python3 "${CLAUDE_SKILL_DIR}/check.py" --json
python3 "${CLAUDE_SKILL_DIR}/check.py" --no-write                # look without recording
python3 "${CLAUDE_SKILL_DIR}/check.py" --now "2026-10-19 09:55"  # pin the clock (IST)
```

## What it reads and writes

| file | what |
| --- | --- |
| `trader-in/orders.json` | the proposed orders (trader-in-budget, or trader-in-broker's flatten), Kite field names |
| `trader-in/config.json` | the limits (trader-in-budget ships `config.example.json`) |
| `trader-in/portfolio.json` | cash and holdings; if missing, a fresh account funded with the budget |
| `trader-in/prices.json` | a fresh price raises the entry it measures risk from; also values holdings; `detail.<SYM>.prev_close` feeds the circuit check |
| `trader-in/holidays.json` | optional `{"YYYY-MM-DD": "name"}`: added to the built-in NSE holiday list |
| `trader-in/state/broker.json` | what was placed today: duplicates, trades per day, daily loss |
| `trader-in/state/risk.json` | the verdicts it writes, with a fingerprint of each exact order |

The fingerprint hashes the order's identity fields (`exchange`, `tradingsymbol`,
`transaction_type`, `quantity`, `order_type`, `product`, `validity`, `variety`,
`price`, `trigger_price`) with the same function trader-in-broker uses, so a
changed order is "not ready" until it is checked again. Notes on the order
(`why`, `plan`, `costs`, the stop and target legs) are not part of it.

## Entries and exits

An **entry** opens or adds to a position: a buy, or a sell that would go
short. An **exit** only reduces what you already hold. Getting out must
always be possible, so an exit is checked for format, asset and short sales
only. Every other rule (day limits, entry window, loss, reward:risk, blocked
list, size, duplicates) turns into a warning for an exit, never a BLOCK.

## The checks

Orders are checked in file order, as if each passed order had filled, so a
batch that is fine order by order but breaks a limit together is caught.

| check | blocks when |
| --- | --- |
| format | no tradingsymbol, transaction_type not BUY or SELL, quantity not a whole number above 0, an unknown order type (MARKET, LIMIT, SL, SL-M), a LIMIT or SL order with no price, an SL or SL-M order with no trigger price, unknown validity or variety, exchange not NSE or BSE |
| intraday | `product` is not MIS while `intraday_only` is true (CNC delivery and NRML are not part of this pack). This replaces the US pattern-day-trader guard: India has no PDT rule |
| asset | a futures or options symbol while `allow_fno` is false; anything that is not an NSE/BSE cash-equity trading symbol |
| short | a sell of more than you hold (`allow_short` false) |
| blocked | (entries) the symbol is on the `blocked` list |
| size | (entries) under `min_order_inr` or over `max_order_inr` |
| position | (entries) the stock would be over `max_position_pct` of the account |
| cash / margin | (entries) the margin the order needs (value / `mis_leverage`; 1 means cash only) is more than your cash, or leaves less than the cash buffer |
| circuit | (entries) with a known price band, the entry or the target is within 1 % of (or beyond) the upper or lower circuit limit |
| stop | (entries) no stop while `require_stop` is true (`stop_loss_trigger_price`, or the order's plan stop); a stop on the wrong side of the entry |
| loss | (entries) quantity x (entry minus stop) over `max_loss_per_trade_inr` |
| reward:risk | (entries) (target minus entry) / (entry minus stop) under `min_reward_risk` |
| net r:r | (entries) the same after the round-trip costs, under `min_net_reward_risk` |
| daily loss | (entries) the max losses at the stops of today's entries, plus this one, over `max_daily_loss_inr` |
| trades | (entries) `max_trades_per_day` entries already placed today |
| window | (entries) before `no_entries_before` (09:20) or after `no_entries_after` (14:45) IST, at or after `flat_by` (15:10), or the market is closed |
| duplicate | (entries) the same symbol and side twice in one batch, or already placed today |
| daily limit | (entries) `max_orders_per_day` orders already placed today |

How the numbers work:

- **The entry it measures from**: the limit price for a LIMIT or SL order. For
  a market order, the worse for the trade of the plan's entry and a fresh price
  from `trader-in/prices.json` (under 15 minutes old): higher for a buy, lower
  for a short sale. A plan written at 09:50 cannot understate the risk at
  10:30 after the price ran. An older price is not used, and it says so.
- **Costs**: intraday equity, 2026 rates in the `costs` config (brokerage the
  lower of Rs 20 or 0.03 % of turnover per order, STT 0.025 % on the sell side,
  exchange charge, SEBI fee, 18 % GST on fees, stamp duty on the buy side;
  check your broker's contract note). The loss check is on the GROSS loss at
  the stop; if the loss with costs goes over the limit it is a warning. The net
  reward:risk is a block when under `min_net_reward_risk` (default 0.8): a 1R
  trade always loses some of its reward to costs, and a tiny stop loses most
  of it.
- **Daily loss** counts the full gross max loss of every entry placed today,
  win or lose, as trader-in-broker logged it. Three full-size trades use up a
  Rs 1,500 day at a Rs 500 max loss.
- **The window** is IST (fixed UTC+5:30, no daylight saving), worked out in the
  tool, never from the computer's clock zone. The session is 09:15 to 15:30;
  weekends, NSE holidays and the Muhurat evening are closed. Brokers square
  off MIS positions around 15:15 to 15:20, so entries stop at 14:45 and
  everything should be flat by 15:10. NSE has no early-close days. The holiday
  list is built in for 2026 and, for 2027, only for the fixed-date holidays: it
  warns about this, and must be checked against the NSE circular every year
  (add corrections in `trader-in/holidays.json`). Set the `no_entries_*` and
  `flat_by` values to null to switch the window off.
- **The circuit check** needs a band (`price_band_pct` in the config, the order's
  plan, or the plan's own `price_band_pct`: 2, 5, 10 or 20) and a previous close
  (`plan.prev_close` or `detail.<SYM>.prev_close` in `prices.json`). It
  computes the limits on the Rs 0.05 tick and blocks an entry or target within
  `band_proximity_pct` (1 %) of one: a stock that freezes at its circuit may not
  fill your order or your stop. F&O-listed stocks have no band. With no band
  or no previous close it says "circuit band unchecked": that is a gap in the
  check, not a pass, so tell the user. Illiquid or ASM/GSM-list stocks are not
  checked at all (the data is not free): the user should look.
- **Margin**: with `mis_leverage` 1 the whole order value has to be in cash. A
  higher value divides the value by the leverage, and a warning says that a
  loss is still on the full position.

Warnings do not block, but say them to the user: a LIVE account, an off-tick
price, a stop that lives only in the plan and not on the order, a price too old
to use, leverage on, loss at the stop over the limit once costs are added, a
2027 date with a part-filled holiday list.

## Steps

1. If the price may have moved since the plan, refresh it first
   (trader-in-alerts: `alerts.py quote RELIANCE --write`).
2. Run `check.py`. Exit code 0 means every order passed, 1 means at least one
   was blocked.
3. Tell the user the result in plain words, order by order: the max loss at
   the stop (and with costs), reward:risk before and after costs, and how much
   of today's limits it uses. For a BLOCK, give the reason and the fix (fewer
   shares, a closer stop from trader-in-exit, wait for the window, or skip the
   trade). Never change a limit yourself.
4. If the order changes in any way, run the check again. trader-in-broker
   matches each order to its verdict by fingerprint, so an edited order is not
   ready until it passes again, and a verdict from yesterday does not count
   today.

## Example: RELIANCE

The order from trader-in-budget for the plan computed from real RELIANCE.NS
bars of Monday 2026-10-19 (entry 1227.80, stop 1215.35, target 1240.25, 40
shares), at 09:55 IST on a fresh Rs 1,00,000 paper account with the example
config. (The tool's own output, for these exact inputs.)

```
PASS  #1 buy RELIANCE 40 shares, entry
          circuit band unchecked: no price_band_pct or previous close known (...)
          entry 1227.80 (the plan's entry), stop 1215.35, target 1240.25: risk 12.45 a share
          max loss Rs 498 gross, Rs 549.76 with costs (limit Rs 500), reward:risk 1.00 (min 1), 0.81 after costs
          today before this: 0 of 3 trades, Rs 0 of Rs 1,500 daily loss
        ~ with costs (Rs 51.76) the loss at the stop is Rs 549.76, over your Rs 500 max loss

1 passed, 0 blocked at 2026-10-19 09:55 IST. Cash after the passed orders: Rs 50,888 (paper account).
```

One more share (41) is blocked: 41 x 12.45 = Rs 510.45 at the stop, over the Rs 500
limit. At 09:15 the same order is blocked by the window (no entries before
09:20); at 14:50 (after 14:45) and from 15:10 it is blocked too. A product of CNC
is blocked by the intraday rule. With a 5 % band and a previous close of
1181.00, the upper circuit is 1240.05 and the entry and the 1240.25 target are
flagged. The 15:12 sell that closes a held position passes even though it is
past the entry window: it is an exit.

## Rules

- A PASS only means the order is allowed to be shown to the user. It is not a yes.
- Every number comes from the config, the order, the portfolio, the prices or the broker log.
- Free Yahoo prices are unofficial and can lag; the broker's price is the one that fills, and a
  stop can fill worse than its price in a fast market or not at all at a circuit limit.

## What it never does

It never places an order, never edits an order to make it pass, never
loosens a limit, never blocks a sell that only gets the user out, and never
treats a PASS as the user's yes.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-in-broker, and only when all three hold: trader-in-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- Intraday (MIS) only. No F&O, no delivery, no margin or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
- Tax: intraday equity gains are speculative business income taxed at your slab rate. Check with a CA.
