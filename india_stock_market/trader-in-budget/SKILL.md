---
name: trader-in-budget
description: >-
  Budget Manager for Indian equities (NSE/BSE, intraday MIS). Sizes every
  position to your budget and your max loss per trade, in whole shares.
  Reads the trade plan from trader-in-exit (entry, stop, target), finds the
  whole shares that fit inside four limits (max loss per trade in rupees,
  position cap, max order, cash after your buffer, optionally widened by MIS
  leverage), says which limit decided it, rounds every price to the Rs 0.05
  tick, shows the full cost breakdown (brokerage, STT, exchange charge, SEBI
  fee, GST, stamp duty) and the loss and profit before and after costs, and
  writes ONE order with its stop-loss and target legs to
  trader-in/orders.json in the field names of the Zerodha Kite order API. A
  stop too far away for your max loss is a plain refusal, not a smaller
  order. Nothing is placed. Use when the user says "how many shares", "size
  this trade", "how much should I buy", "I have Rs 1 lakh", "I only want to
  risk Rs 500 a trade", "set my rules", "keep 10% in cash", "what will the
  brokerage and STT be", or after /trader-in-exit writes a plan.
argument-hint: "[budget in rupees]"
---

# trader-in-budget

The Budget Manager turns a plan ("buy RELIANCE at 1227.80, stop 1215.35")
into an exact order ("buy 40 shares, MIS"), inside rules the user sets once.
The stop decides the size: the further away the stop, the fewer shares. It
writes a proposal only. trader-in-risk checks it and trader-in-broker asks
the user yes or no. Intraday trading loses most people money. Sizing to a max
loss keeps each loss small; it does not make a trade win. Education and
tooling, not financial advice.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py"                        # trader-in/plan.json + trader-in/config.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --write                # write trader-in/orders.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --limit --write        # a limit order at the plan's entry
python3 "${CLAUDE_SKILL_DIR}/size.py" --limit 1227.80 --json # a limit order at 1227.80
python3 "${CLAUDE_SKILL_DIR}/size.py" --weights RELIANCE=40,ITC=60 --prices trader-in/prices.json   # weights mode, below
```

`--now "2026-10-19 09:55"` pins the clock (IST). A plan for another day is
refused: make a new one with trader-in-exit.

## What it reads and writes

| file | what |
| --- | --- |
| `trader-in/config.json` | the rules (start from `config.example.json` in this folder) |
| `trader-in/plan.json` | the trade: symbol, entry, stop, target, setup, flat-by time (trader-in-exit writes it) |
| `trader-in/prices.json` | optional: a fresh price worse than the plan's entry means a bigger risk (trader-in-alerts writes it) |
| `trader-in/portfolio.json` | optional: its cash caps the size (trader-in-broker keeps it) |
| `trader-in/orders.json` | the one proposed order it writes with `--write` |

## Step 1: set the rules once

If `trader-in/config.json` does not exist, copy `config.example.json` into
`trader-in/config.json` and ask the user for each value in plain words:

- **budget**: how much money this is for, in rupees. Only money they can afford to lose.
- **cash_buffer_pct**: how much always stays in cash (default 10).
- **max_loss_per_trade_inr**: the most one trade may lose if the stop fills at the stop (default Rs 500).
- **max_position_pct**, **max_order_inr**, **min_order_inr**: the biggest position (75% of the
  budget), the biggest order (Rs 80,000) and the smallest order (Rs 500).
- The day limits trader-in-risk enforces: **max_daily_loss_inr** (1500), **max_trades_per_day** (3),
  **min_reward_risk** (1.0), **min_net_reward_risk** (0.8, after costs), **require_stop** (true),
  **no_entries_before** / **no_entries_after** ("09:20" / "14:45") and **flat_by** ("15:10"), all IST.
- **exchange** (NSE or BSE) and **product** (MIS: intraday, the only one this pack uses).
- **mis_leverage**: 1 means cash only, no borrowed money. See the margin note below.
- **blocked**: symbols they never want to trade.
- **costs**: every charge rate, so they can match their own broker's contract note.
- Keep **paper** true until they have watched it work. Zerodha Kite has no paper account: "paper" means
  trader-in-broker prints the ticket and does NOT call the order tool.

## Step 2: size the trade

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py" --write
```

Whole shares only. The size is the smallest of four limits:

| limit | shares |
| --- | --- |
| max loss | `max_loss_per_trade_inr` / risk a share (entry minus stop), on the GROSS loss |
| position cap | budget x `max_position_pct` / entry |
| max order | `max_order_inr` / entry |
| cash | (budget minus the cash buffer) x `mis_leverage` / entry, never more than the cash in `trader-in/portfolio.json` |

**Tick.** NSE prices move in steps of Rs 0.05. The entry (or limit) goes to
the nearest tick, the stop goes AWAY from the entry (a slightly bigger risk,
so slightly fewer shares), the target goes toward the entry (a slightly smaller
reward).

**The entry it sizes at**: the limit price with `--limit`. For a market
order, the plan's entry, or the price in `trader-in/prices.json` if it is
fresh (under 15 minutes old) and worse for the trade (higher for a buy). A
price that ran toward the target since the plan means a bigger loss at the
same stop, so fewer shares. A better price never shrinks the risk.

**Margin (optional).** With `mis_leverage` 1, the default, a trade needs its
whole value in cash. Set it to 2, 5 or whatever the broker gives for that
stock and the cash limit widens, and the report shows the margin blocked. Be
honest with the user: leverage does not change the loss at the stop, which is
still on the full position, but it makes a gap or a missed stop far more
painful, and the broker can square off early if margin runs short. Never
raise it for the user without them saying so.

**Costs.** Intraday equity, rates as of 2026, all in `costs` (check your
broker's contract note): brokerage the lower of Rs 20 or 0.03 % of turnover on
each order, STT 0.025 % on the sell side only, the exchange transaction charge
(NSE 0.00297 %), the SEBI turnover fee (Rs 10 a crore), 18 % GST on brokerage
+ exchange + SEBI fees, and stamp duty 0.003 % on the buy side. The report
and `orders.json` show every line at the target and at the stop, the loss at
the stop with and without costs, the profit at the target with and without
costs, and reward:risk both ways. (Delivery trades pay STT 0.1 % on both sides
and are not part of this pack.)

It refuses, and writes no order, when: the size is zero shares, the order is
under the minimum, reward:risk is under `min_reward_risk`, reward:risk after
costs is under `min_net_reward_risk`, the stop is on the wrong side of the
entry, the target is on the wrong side (the move already happened), the plan
is for another day, the symbol is blocked, `product` is not MIS, or the plan
is a short sale while `allow_short` is false (MIS short selling is allowed on
the exchange, but off by default here). Say the reason to the user in one
line.

## Step 3: show the user

Show the four limits, which one decided the size, the shares, the rupees, the
gross loss at the stop and the loss with costs, and the cost table. Say plainly
that a stop is an order, not a promise: in a fast market it can fill beyond the
stop, and a stock hitting its circuit limit may not trade at all. Then hand
over to `/trader-in-risk`.

## The order it writes

Field names follow the Zerodha Kite order API (`exchange`, `tradingsymbol`,
`transaction_type`, `quantity`, `product`, `order_type`, `validity`,
`variety`, `tag`). Kite discontinued bracket orders, so the stop and the
target are written as legs of this one proposal, and trader-in-broker turns
them into a separate SL / SL-M order and a separate LIMIT order after the
entry. Regular orders are not linked: when one leg fills the other is NOT
cancelled automatically, and the user has to cancel it. `stop_order_type`
(default `SL-M`) can be `SL`, in which case a limit price a little below the
trigger (`sl_limit_buffer_pct`) is added.

## Example: RELIANCE, 2026-10-19

The plan comes from the real RELIANCE.NS 5-minute bars in this pack's test
fixtures, an opening-range breakout: entry 1227.80 at 9:50 AM, stop 1215.35 (the
opening-range midpoint), target 1240.25 (1R). Risk 12.45 a share. Rules:
Rs 1,00,000 budget, 10% cash buffer, Rs 500 max loss. (An illustration of the
math; always run the tool for a live plan.)

| limit | the math | shares |
| --- | --- | --- |
| max loss | Rs 500 / 12.45 | **40 (decides it)** |
| position cap | 75% of Rs 1,00,000 = Rs 75,000 / 1227.80 | 61 |
| max order | Rs 80,000 / 1227.80 | 65 |
| cash | Rs 1,00,000 minus Rs 10,000 = Rs 90,000 / 1227.80 | 73 |

40 shares = Rs 49,112. Gross loss at the stop: 40 x 12.45 = Rs 498. Costs
for the round trip come to Rs 52.40 at the target and Rs 51.76 at the stop
(brokerage Rs 29.62 / 29.32, STT 12.40 / 12.15, exchange charge 2.93 / 2.90,
SEBI 0.10, GST 5.88 / 5.82, stamp 1.47). So the loss at the stop with costs is
Rs 549.76, the profit at the target after costs is Rs 445.60, and a 1.00
reward:risk is 0.81 after costs. It writes:

```json
{"exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "BUY", "quantity": 40,
 "product": "MIS", "order_type": "MARKET", "validity": "DAY", "variety": "regular", "tag": "traderin",
 "stop_loss_order_type": "SL-M", "stop_loss_trigger_price": 1215.35, "target_price": 1240.25,
 "exit_transaction_type": "SELL",
 "why": "opening-range breakout on RELIANCE: 40 shares, bound by your Rs 500 max loss per trade (40 x 12.45 = Rs 498 gross at the stop, Rs 549.76 with costs)",
 "plan": {"entry": 1227.8, "stop": 1215.35, "target": 1240.25, "risk_per_share": 12.45, "max_loss": 498.0,
          "max_loss_incl_costs": 549.76, "reward_risk": 1.0, "net_reward_risk": 0.81, "setup": "orb",
          "entry_time": "9:50 AM", "flat_by": "15:10", "mis_leverage": 1.0, "margin_required": 49112.0},
 "costs": {"at_target": {"brokerage": 29.62, "stt": 12.4, "exchange": 2.93, "sebi": 0.1, "gst": 5.88, "stamp": 1.47, "total": 52.4},
           "at_stop": {"...": "same lines at the stop"}}}
```

`why`, `plan` and `costs` are notes for trader-in-risk and trader-in-broker.
They are never sent to Kite. With the stop far lower, one share could risk more
than the whole max loss: no order. If the price ran up to 1229.40 before the
order, the same plan sizes to 35 shares at 14.05 a share and reward:risk falls to
0.77: refused, because the move it was waiting for has mostly happened.

## Weights mode (kept from v1)

`--weights RELIANCE=30.67,TCS=17.56` or `--targets FILE` (`targets.example.json`
here, with ILLUSTRATIVE made-up weights: not a recommendation) splits a budget
across a list by weight, in whole shares, so every symbol needs a price
(`--prices trader-in/prices.json`): the cash buffer comes off the top, weights
are renormalised to 100, any stock over `max_position_pct` is pinned at the cap
and its excess shared out, slices under the minimum order are dropped, and one
more share at a time goes to the stock furthest below its slice. Kite takes no
rupee amounts, so there is no notional or fractional mode. These are plain
market buys (MIS) with no stop: trader-in-risk blocks them while
`require_stop` is true and counts each one against `max_trades_per_day`. This
pack does not place delivery (CNC) orders.

## Rules

- Proposals only. This skill never calls a broker tool.
- Never size money the user has not said is for this. Ask for the budget and the max loss.
- Every number comes from the config, the plan or the prices. Nothing is guessed.
- No projections: never say what a trade will make. A target is a plan, not a forecast.
- Free Yahoo prices are unofficial and can lag. The broker's price is the one that fills.
- Costs are estimates from published 2026 rates: tell the user to check the contract note.

## What it never does

It never places, approves or schedules an order, never raises a limit on its
own, never shrinks a stop to fit more shares, never turns leverage on by
itself, and never sizes F&O, delivery or (unless `allow_short` is set) short
positions.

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
