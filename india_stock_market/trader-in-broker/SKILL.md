---
name: trader-in-broker
description: >-
  Order Executor for Indian equities (NSE/BSE). Sends approved orders to your
  broker, dry-run by default, never without your yes. Shows each order as a
  plain ticket (entry, then the stop-loss and target exit orders, and the max
  loss at the stop) plus the exact arguments for the Zerodha Kite MCP order
  tool (Dhan as an alternative), records your yes word for word, then Claude's
  own Allow once / Deny card asks again. Builds the order that closes an
  intraday (MIS) position by your flat-by time (15:10 IST), records fills, and
  logs each trade's max loss so trader-in-risk can hold the daily limit.
  Covers connecting the Kite MCP server (login in the browser, no keys in
  chat) and setting order tools to "Needs approval". Use when the user says
  "place the order", "buy it", "execute", "send it to Zerodha", "close my
  position", "square off", "flatten", "connect Kite", "connect Dhan", or after
  /trader-in-risk passes.
argument-hint: "[order number]"
---

# trader-in-broker

The Order Executor is the only skill in this pack that can lead to a real
order, so it is the strictest. An order reaches the market only after three
separate gates, every time, for every order:

1. **trader-in-risk passed this exact order today** (matched by fingerprint).
2. **The user typed an explicit yes for this one order** in the chat.
3. **The user clicked Allow once** on Claude's own permission card, which
   appears because the order tool is set to "Needs approval".

Two yeses from the user, one PASS from the rules. No yes, no order.

**Kite has no paper account.** So `"paper": true` (the default in
`trader-in/config.json`) means a **dry run**: the ticket is shown, READY, and
the user's yes is recorded, but Claude must **not call the order tool**. It
records the result as a paper dry run and moves on. A live order needs
`"paper": false` in the config **and** the user's explicit yes for that exact
order. Switching to live is the user's own edit, never Claude's. Paper first,
always: run the whole flow in dry-run for a while before turning it off.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/ticket.py" show                     # every ticket, READY or not
python3 "${CLAUDE_SKILL_DIR}/ticket.py" approve --index 1 --reply "yes"
python3 "${CLAUDE_SKILL_DIR}/ticket.py" result --index 1 --status placed --broker-id ID --filled-qty 10 --filled-price 1500
python3 "${CLAUDE_SKILL_DIR}/ticket.py" fill --symbol RELIANCE --side sell --qty 10 --price 1512
python3 "${CLAUDE_SKILL_DIR}/ticket.py" flatten --symbol RELIANCE --qty 10
python3 "${CLAUDE_SKILL_DIR}/ticket.py" log
```

`ticket.py` never talks to a broker and contains no code that sends an
order. It renders tickets, checks that a reply is a real yes for that order,
builds the flatten order, and keeps the log in `trader-in/state/broker.json`.
`--now "2026-10-19 10:15"` pins the clock (IST, UTC+5:30, no DST).

## What it reads and writes

| file | what |
| --- | --- |
| `trader-in/orders.json` | the proposed orders (trader-in-budget writes it; `flatten` replaces it) |
| `trader-in/state/risk.json` | trader-in-risk's verdicts; only a PASS from today is READY |
| `trader-in/state/broker.json` | every yes, no, placed, failed and filled, with each entry's max loss |
| `trader-in/portfolio.json` | cash and shares, updated by `fill` and by `result --filled-qty` (long-only ledger) |
| `trader-in/plan.json` | the flat-by time for `flatten` |

## The order fields (Kite naming)

`exchange` NSE (or BSE), `tradingsymbol` (RELIANCE, M&M, BAJAJ-AUTO),
`transaction_type` BUY/SELL, `quantity` (whole shares), `order_type`
LIMIT / MARKET / SL (stop-loss with a limit) / SL-M (stop-loss market),
`product` **MIS** (intraday) or CNC (delivery; this pack is intraday only, the
ticket warns on anything else), `validity` DAY, `variety` regular (co/amo
exist at Kite; bracket orders are discontinued), `price`, `trigger_price`,
`tag`. Prices must be multiples of the Rs 0.05 tick; the ticket warns when
they are not. The ticket adds a `tag` (`tin` + the order's fingerprint) so you
can find the order in Kite's order book. `stop` / `target` (also read from
`plan`) and `why` are ours and are never sent.

**Stop-loss and target.** Without bracket orders, the entry is one order and
the protection is two more, placed **after the entry fills**: an SL
stop-loss (trigger at the stop, limit a small buffer beyond it, default 0.3%,
config `sl_limit_buffer_pct`, so it still fills in a fast move) and a LIMIT
target. `show` prints both as their own exact arguments. They are **regular
orders, not OCO**: when one fills, the other stays open until the user cancels
it. Each leg goes through trader-in-risk and the user's yes like any order.
(Kite's GTT orders are an option for multi-day triggers; they are not used
for intraday here.)

## Setup A: Zerodha Kite MCP (default)

Zerodha hosts the official Kite MCP server at `https://mcp.kite.trade/mcp`.
The user needs a Zerodha account. Checked against Zerodha's public docs, but
tool names and limits change, so **read the tool list the connector shows and
use its names**; where this file says "the order tool" it means the
connector's order-placing tool (today `place_order`), and its read-only tools
(holdings, positions, margins, quotes, orders) are for looking, not trading.

1. Add it in Claude: Customize > Connectors > Add custom connector, URL
   `https://mcp.kite.trade/mcp`. Or in Claude Desktop's config use the
   `kite_mcp_config.example.json` here (it runs `npx mcp-remote` against that
   URL; needs Node.js). Claude Code: `claude mcp add --transport http kite https://mcp.kite.trade/mcp`.
2. The first call opens a Kite login in the browser. The user signs in there.
   **Passwords, PINs, TOTP codes and API keys never go in the chat.** Never
   ask for them, and if the user pastes one anyway, tell them to change it.
   The session expires daily (Kite logs everyone out each morning).
3. **Set the tool permissions** (Customize > Connectors > kite): the order
   tool and any tool that modifies or cancels an order: **Needs approval**,
   never Always allow. Anything that touches GTT, mutual funds or other
   products: **Blocked** unless the user has a reason and says so. Read-only
   tools are fine on Always allow.
4. Check it: ask Claude for the user's margins or positions (read only) and
   confirm it is the right account.

In Claude Code, keep the order tool on ask in `.claude/settings.json`:
`"permissions": {"ask": ["mcp__kite__place_order"]}` (use the real tool
name), and never put an order tool in `allow`.

## Setup B: Dhan (alternative)

Dhan publishes an MCP server for its API (see Dhan's developer docs,
dhanhq.co, for the current URL and login steps; not verified here). Set
`"broker": "dhan"` in `trader-in/config.json`. Tickets then show Dhan's field
names (`securityId`, `exchangeSegment` NSE_EQ, `productType` INTRADAY,
`orderType` STOP_LOSS and so on). Dhan identifies stocks by a numeric
`securityId`: put it in the order as `security_id` (from Dhan's instrument
list), otherwise the ticket prints a "LOOK UP" placeholder that must be
replaced before anything is sent. Same three gates, same Needs approval rule.

Upstox and Angel One have their own APIs and may have MCP servers too; the
ticket does not map them yet (`"broker": "upstox"` still renders the Kite
field names for reference). Do not send those without translating the fields
yourself and checking each one.

## Steps: the entry

1. `ticket.py show`. Only READY tickets go to the user. A ticket that is NOT
   READY or BLOCKED goes back to `/trader-in-risk`. A "check:" line (tick size,
   non-MIS product, fractional quantity) means fix the order first.
2. Show ONE ticket and ask: "Approve this order? Reply yes or no." One order
   per question. Never offer "yes to all".
3. Run `ticket.py approve --index N --reply "<the user's reply, word for word>"`.
   If it prints "Not recorded", the reply was not an explicit yes for this
   order (for example "sure", "yes to all", or a yes that names a different
   stock or amount). Ask again. Never turn a reply into a yes yourself.
4. Paper mode (`"paper": true`): stop here. Do not call the order tool.
   `ticket.py result --index N --status placed --note "paper dry run"`.
   Live mode: only after "Recorded your yes", call the order tool with exactly
   the arguments the ticket printed. Claude's card appears: Allow once or Deny.
5. Live: record what happened: `ticket.py result --index N --status placed
   --broker-id <id> --filled-qty Q --filled-price P` (read the fill from the
   connector's orders/positions), or `--status denied`, or `--status failed`
   with `--note`. A failed or rejected order is not retried without a new
   check and a new yes.
6. When the entry has filled, put the stop-loss on straight away: it is its
   own order with its own risk check and yes. An unprotected position is the
   one thing this skill exists to avoid.

## Steps: while it is open, and out by the close

- trader-in-alerts watches the stop, the target and the flat-by time
  (`alerts.py add --from-plan`). Nothing watches for you once the app is closed.
- When the stop-loss or the target fills, cancel the other leg (it is not
  OCO), and record the fill: `ticket.py fill --symbol RELIANCE --side sell --qty 10 --price 1512`.
- By `flat_by` (15:10 IST), anything still open gets closed. Brokers auto
  square-off intraday (MIS) positions around 15:15-15:20 IST, often with a fee,
  so do not wait for it.
  1. Ask the broker how many shares are held: the connector's positions tool (read only).
  2. `ticket.py flatten --symbol RELIANCE --qty 10` writes a market sell for
     those shares to `trader-in/orders.json`. `--side buy` closes an intraday
     short; `--limit PRICE` uses a limit order instead of market (useful if
     the broker rejects market orders for that stock).
  3. `/trader-in-risk`. An order that only closes what the user holds is never
     blocked by the daily limits or the entry window.
  4. `ticket.py show`, then the user's yes for that one order, as above.
  5. **Cancel the open stop-loss and target orders first** (the connector's
     orders tool lists them; each cancel needs approval). Otherwise a leg can
     fill after you close and open a brand-new position the other way. Then
     place the ticket, then `result`.

## Costs on the ticket

The max-loss line shows the gross loss at the stop and, next to it, the loss
including round-trip costs for an intraday equity trade on NSE: brokerage
(lower of Rs 20 and 0.03% per executed order), STT 0.025% on the sell side,
the NSE transaction charge (0.00297% of turnover), the SEBI fee (Rs 10 per
crore), 18% GST on brokerage + transaction + SEBI fees, and stamp duty
(0.003%) on the buy side. Rates are as of 2026 and live in `ticket.py` and the
config (`brokerage_flat`, `brokerage_pct`, `stt_sell_pct`, `txn_pct`,
`sebi_pct`, `gst_pct`, `stamp_buy_pct`). Check your broker's contract note;
it is the truth, this is an estimate.

## Example: the reel (illustrative numbers, not a quote)

```
ORDER 1 of 1, PAPER / DRY RUN, nothing will be sent, Zerodha Kite
  BUY 10 RELIANCE (NSE), limit Rs 1,500, MIS intraday, good for today
  then, once it fills: SELL 10 SL stop-loss, trigger Rs 1,494, limit Rs 1,489.50
  and: SELL 10 LIMIT target Rs 1,512
  these are separate orders, not OCO: when one fills, cancel the other yourself
  max loss about Rs 60 gross if the stop fills at 1494.00; about Rs ... with costs ...
  READY: trader-in-risk PASS, waiting for your yes
```

The user replies "yes". Claude records it. In live mode Claude then calls the
order tool and the card reads "Claude wants to use Place order" with the
arguments and two buttons: Allow once, Deny. The `why` and the plan stay in the file.

## What it never does

- Never places an order without all three gates, and never two orders on one yes.
- Never calls the order tool in paper mode.
- Never places orders from a scheduled or background task: nobody is there to say yes.
- Never asks for, reads, stores or repeats passwords, PINs, TOTP codes or API keys.
- Never switches `"paper"` to false. The user does that themselves.
- Never touches F&O, delivery (CNC), GTT or margin products unless the user turns that on and confirms.
- Never promises a fill price: a market order and a stop fill at whatever the market gives, and an
  SL-limit can fail to fill in a gap.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper (dry run) by default. Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-in-broker, and only when all three gates hold.
  Never set an order tool to "Always allow".
- Intraday trading in India is risky and most retail intraday traders lose money (SEBI's own studies
  say so). Gains are taxed as speculative business income: check with a CA.
- Day trades only (MIS): no overnight hold, no F&O (lot sizes, margins) unless the config allows it.
- Broker credentials live in the broker's own login page, never in the chat.
