---
name: trader-in-exit
description: >-
  Exit Planner for NSE and BSE intraday stocks. Sets your stop and your target
  before you enter, so you know when to get out. Reads the entry from
  trader-in-entry (or a price you give), puts the stop at the opening-range
  midpoint by default (or the range low, your price, a percent, or a multiple
  of the ATR), rounds it down to the 0.05 tick, and sets the target at 2R (or
  1R, or your price). Shows the reward:risk gross and net of the round-trip
  intraday costs (brokerage, STT, exchange charges, GST, stamp duty). Refuses a
  stop at or above the entry, a target at or below it, or a stop too tight to
  survive the spread, and says why. Writes trader-in/plan.json for the Time
  Machine, the Budget Manager and Price Alerts. Long side only. Use when the
  user says "where's my stop", "set my stop and target", "plan the exit", "when
  do I get out", "stop loss", "what's my R", "risk reward", "what will costs
  take", or right after /trader-in-entry triggers, before /trader-in-timemachine.
argument-hint: "[--stop or-mid|or-low|price:X|pct:X|atr:K] [--target 2R|1R|price:X] [--qty N]"
---

# trader-in-exit

The Exit Planner decides how a trade ends before it starts. The stop is where
the setup has failed. The target is where you take what you came for. Both
are set BEFORE the entry, written down and handed on, so nobody has to decide
anything in the middle of a fast move. A stop is a plan, not a guarantee: a
gap, a circuit limit or a fast market can fill past it. Day trading loses
most people money, and a neat plan does not change that. This is education
and tooling, not financial advice.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).
Prices are in rupees (shown as Rs 1,215.35, with Indian digit grouping in the
text; the JSON stays plain numbers). Times are IST.

```bash
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan                          # trader-in/entry.json: midpoint stop, 2R target
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --stop or-mid --target 1R --qty 8 --write
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --stop atr:1.5           # needs the session's bars (Yahoo or --offline)
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --symbol RELIANCE --entry 1227.80 --or-high 1223.40 --or-low 1207.30
python3 "${CLAUDE_SKILL_DIR}/exit.py" show                          # the current trader-in/plan.json
```

Other flags: `--flat-by 15:10`, `--json`, `--now "2026-10-19 09:55"` (IST),
`--entry PRICE` with a waiting entry.json to plan ahead, `--setup level`,
`--exchange BSE`, `--tick 0.05`, `--offline FILE` (a saved Yahoo chart JSON
for an ATR stop).

## What it reads and writes

| file | what |
| --- | --- |
| `trader-in/entry.json` | the trigger from trader-in-entry: symbol, entry price, time, bar, opening range |
| `trader-in/config.json` | `flat_by` (15:10), `min_reward_risk` (1.0: a note here, trader-in-risk enforces it), `max_loss_per_trade_inr` or `qty` (for the cost estimate) and the cost rates below |
| Yahoo chart API | only for an `atr:K` stop: the session's bars up to the entry bar, free and unofficial |
| `trader-in/plan.json` | with `--write`: entry, stop and its rule, target and its R, risk a share, reward:risk gross and net, the costs, flat by. trader-in-timemachine, trader-in-budget and trader-in-alerts read it |

## Stops and targets

| stop | where it goes |
| --- | --- |
| `or-mid` | the opening-range midpoint (the default for an opening-range breakout) |
| `or-low` | the opening-range low: wider, so fewer shares for the same max loss |
| `price:X` | your price |
| `pct:X` | X percent under the entry |
| `atr:K` | K times the 14-bar ATR under the entry, on the session's bars up to the entry bar. With fewer than 14 bars by then it averages all of them and says so |

A level setup has no opening range to lean on, so it needs a stop you name.

- **Rounding.** Every price sits on the 0.05 tick. The stop rounds AWAY from
  the entry (down, for a long). Risk = entry minus stop. Target = entry + R x
  risk, rounded half up to the tick. `2R` by default; `1R`, `1.5R` or
  `price:X` also work. A stock with another tick size: `--tick` or
  `tick_size` in the config.
- **Refused, with the reason.** A stop at or above the entry. A target at or
  below it. A risk under 0.05% of the price: too tight to survive the
  spread, normal wiggle would stop you out. An entry.json that has not
  triggered (unless you give `--entry`). A short: this pack plans longs only.
- **Flat by.** 15:10 IST by default (or `flat_by` in the config). Out by
  then, win or lose, no overnight hold. Brokers auto-square-off intraday
  (MIS) positions around 15:15 to 15:20 and may charge a fee for it, so a
  later flat-by gets a warning. An entry at or after the flat-by time is
  refused.
- **Price bands.** Stocks have daily circuit limits (2%, 5%, 10% or 20%; none
  for most F&O stocks). A stop is no use in a stock that is locked at its
  limit. The free data does not show the band: check it on the exchange, and
  `trader-in-risk` flags a target near a band you supply.

## Costs: R gross and net

The plan prints the reward:risk twice: gross (price only) and net of the
round-trip intraday costs for the quantity. The loss at the stop and the
costs of that round trip are the net risk; the gain at the target less the
costs of that round trip are the net reward. It also prints the break-even
price, the first tick at which a win covers its own costs.

| charge | default (NSE cash intraday, rates as of 2026) | config key |
| --- | --- | --- |
| brokerage | the smaller of Rs 20 and 0.03% of the turnover, per executed order | `brokerage_flat`, `brokerage_pct` |
| STT | 0.025% of the sell side only | `stt_sell_pct` |
| exchange transaction charge | 0.00297% of the turnover (NSE; BSE differs) | `txn_pct` |
| SEBI turnover fee | Rs 10 a crore (0.0001%) | `sebi_pct` |
| GST | 18% of (brokerage + exchange charge + SEBI fee) | `gst_pct` |
| stamp duty | 0.003% of the buy side only | `stamp_buy_pct` |

These are the same keys trader-in-broker uses. Check your broker's contract
note: rates and brokerage plans differ. Because the Rs 20 cap is per order,
the costs depend on the quantity: pass `--qty N`, or set
`max_loss_per_trade_inr` in the config (quantity = max loss over the risk a
share), or the plan uses a reference size of 100 shares and says so. (Delivery
trades pay a higher STT on both sides: this pack does not hold overnight.)

## Steps

1. Run it right after `/trader-in-entry` triggers. Before that, `--entry
   PRICE` plans ahead at the level you expect.
2. Use the default stop for an opening-range breakout unless the user names
   another. A level setup needs one: ask.
3. Run `exit.py plan --write` (with `--qty` if the user knows the size).
   Read back the entry, the stop and its rule, the target and its rule, the
   risk a share, reward:risk gross and net of costs, and flat by.
4. If it refuses, say the reason and the fix (a wider stop, a farther
   target). Never loosen anything on your own.
5. Say once that the stop is a plan, not a guarantee.
6. Hand off to `/trader-in-timemachine` to replay the plan, then
   `/trader-in-budget` to size it to the max loss per trade. Offer
   `/trader-in-alerts` for the stop, the target and the flat-by time. Claude
   can keep `entry.py watch` running in the background or on a `/loop` until
   a setup triggers, then come here.

## Example: RELIANCE, Monday 2026-10-19

Real Yahoo bars (the ones the tests replay). The entry is Rs 1,227.80 at 9:50
AM (the 09:45 bar, bar 6) and the opening range is Rs 1,207.30 to Rs 1,223.40.
`exit.py plan --stop or-mid --target 1R --qty 8 --write`:

```
Exit plan: RELIANCE long, Mon 2026-10-19, opening-range breakout on 5-minute bars
  Entry         Rs 1,227.80 at 9:50 AM (bar 6)
  Stop          Rs 1,215.35  opening-range midpoint: (Rs 1,223.40 + Rs 1,207.30) / 2 = Rs 1,215.35
  Target        Rs 1,240.25  1R (one times the risk)
  Risk a share  Rs 12.45 (1.01% of the entry)
  Reward:risk   1.0 gross, 0.81 net of costs (8 shares)
  Costs         Rs 10.34 round trip if stopped out, Rs 10.48 if the target fills; break-even Rs 1,229.15
  Net risk      Rs 109.94 = Rs 99.60 at the stop + Rs 10.34 costs
  Net reward    Rs 89.12 = Rs 99.60 at the target - Rs 10.48 costs
  Flat by       15:10 IST, win or lose: no overnight hold (intraday MIS)
```

The default 2R target would be 1,227.80 + 2 x 12.45 = Rs 1,252.70. At 8 shares
the costs are about a tenth of the risk, which is why a 1R target is 0.81R net:
small positions and small targets are where costs bite. trader-in-budget then
sizes it: a Rs 1,000 max loss per trade buys floor(1000 / 12.45) = 80 shares.

## Rules

- The stop and the target are set before the entry, never after.
- Never move a stop further from the entry once the trade is on.
- Plain numbers only: entry, stop, target, risk a share, reward:risk. It
  never prints a return or promises one.
- Nothing here promises winning trades or money. A 1R target is not a
  prediction that the price gets there.
- Long side only. This pack plans longs only.

## What it never does

It never places an order, never sizes a position, never widens a stop to
make a plan pass, and never calls a stop a guarantee. Cost figures are an
estimate from the rates in the config, not your contract note.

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
