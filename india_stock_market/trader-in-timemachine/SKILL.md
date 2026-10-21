---
name: trader-in-timemachine
description: >-
  Time Machine for Indian equities (NSE/BSE). Replays every possible outcome
  of an intraday trade before you risk a rupee: 10,000 simulated sessions plus
  every past time the setup fired, scored net of Indian intraday costs
  (brokerage, STT, exchange charges, SEBI fee, GST, stamp duty). Takes the
  plan from /trader-in-exit (entry, stop, target), rebuilds the rest of the
  day 10,000 times from the stock's own 5-minute bars over the last 60 days
  (the .NS or .BO symbol on Yahoo), and re-runs the same rule on every past
  session. Prints the odds of target first, stop first, or neither by your
  flat-by time, where the price sits then, the average R before and after
  costs, the history, and one honest verdict, then hands off to
  /trader-in-budget. Use when the user says "run the time machine", "replay
  this trade", "what are the odds", "simulate this trade", "monte carlo",
  "backtest this setup", "how often does this hit the target", "is this a coin
  flip", or after /trader-in-exit writes a plan, before /trader-in-budget.
argument-hint: "[path to plan.json, or SYMBOL]"
---

# trader-in-timemachine

The Time Machine sits between the plan and the money. trader-in-exit has set
the entry, the stop and the target. Before anything is sized or sent, this
skill asks one question: if today plays out like the stock's own last 60
days, how often does this plan hit the target first, the stop first, or
neither, and what is left after Indian intraday costs? It answers with 10,000
replays and with the real record of the same rule on every past session. It is
a simulation built from the stock's own recent bars, not a prediction.
Intraday trading loses money for most people, and a good-looking replay does
not change that. Education and tooling, not financial advice.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run                    # trader-in/plan.json, 10,000 replays, seed 19
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --write            # also save trader-in/timemachine.json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --until 15:05      # end each replay earlier than the default
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --symbol RELIANCE --date 2026-10-19 \
    --entry 1227.80 --stop 1215.35 --target 1240.25 --entry-time "9:50 AM" --qty 80
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" chart --from           # ASCII fan chart of the saved run
```

Other flags: `--replays N`, `--seed N` (default 19), `--window N` (default 2
bars), `--exchange NSE|BSE` (default NSE, or `exchange` in the config),
`--qty N` (shares, for the cost math), `--config PATH`, `--holidays PATH`,
`--offline FILE` (a saved Yahoo chart JSON, `.json` or `.json.gz`, or a folder
holding `<SYMBOL>-60d5m.json.gz`), `--now "2026-10-19 10:15"` (IST) to pin
the clock. Type bare symbols (RELIANCE, M&M, BAJAJ-AUTO); the tool adds
`.NS` (or `.BO` for BSE) for Yahoo and escapes the `&`.

## What it reads and writes

| file | what |
| --- | --- |
| `trader-in/plan.json` | the plan from trader-in-exit: symbol, date, entry, entry_time / entry_bar, stop, stop_rule, target, target_r, opening range, flat_by, optionally `qty` |
| `trader-in/config.json` | optional: `exchange`, `max_loss_per_trade_inr` (sizes the cost math when the plan has no qty), `costs` (every charge rate) |
| `trader-in/holidays.json` | optional `{"YYYY-MM-DD": "name"}`: added to the built-in NSE holiday list |
| Yahoo chart API | one request: 60 days of 5-minute bars (`range=60d&interval=5m`), free and unofficial, can lag |
| `trader-in/timemachine.json` | with `--write`: `{plan, mc, history}` plus the verdict. `mc` holds the odds, percentiles, the net-of-costs numbers, the fan-chart bands, 160 sample paths and a 24-bin histogram |

## How it works

1. **The pool.** The NSE session is 09:15 to 15:30 IST, 75 five-minute bars.
   Yahoo very often returns no price for the last two or three bars
   (15:15 to 15:30), which is also when brokers square off MIS positions. So a
   past session counts when every bar from 09:15 through the 15:10 bar (72
   bars) is present with no holes, and replays end no later than 15:15.
   Muhurat sessions, sessions with a hole before 15:10, and the plan's day
   (and later) are left out and listed. Every bar becomes four ratios to the
   bar before it: open, high, low and close over the previous close.
2. **One replay.** Start at the entry price. For each bar left in the day,
   pick a past bar from the same time of day (plus or minus 2 bars) at
   random, and scale it to the current price. Bar by bar, it checks the stop
   first, then the target. A bar that touches both counts as the stop.
3. **10,000 replays** give four odds. Target first. Stop first. Neither,
   which means the trade was still open at `--until` (default: the plan's
   `flat_by`, else 15:10; never later than 15:15). Green, which means target
   first or above the entry at `--until`.
   R is the target's R at the target, -1 at the stop, and otherwise the
   distance from the entry at `--until` divided by the risk. A gap through
   the stop still counts as -1R here. A real fill can be worse.
4. **Net of costs.** The same replays are also scored after the round-trip
   costs at the plan's share count: brokerage (the lower of Rs 20 or 0.03 % of
   turnover, on each order), STT 0.025 % on the sell side only, the exchange
   transaction charge, the SEBI turnover fee (Rs 10 a crore), 18 % GST on
   brokerage, exchange charge and SEBI fee, and stamp duty on the buy side.
   Rates are the 2026 intraday-equity rates in the `costs` config; check your
   broker's contract note. A small stop costs a lot of R: the same Rs 80 of
   fees is a bigger share of a Rs 400 risk than of a Rs 2,000 risk.
5. **The history.** The plan's own rule (the same opening range, stop rule
   and target R) runs again on every one of those past sessions, entries and
   targets on the Rs 0.05 tick, also net of costs. That is what really
   happened, not a simulation.
6. **The verdict** is one line from the gross numbers. It looks only at the
   replays that hit one side, and asks how often the target came first. A
   bigger target needs to win less often to break even: 1 in (1 + R). That
   is 50 % at 1R, 33 % at 2R, 25 % at 3R. Less than 5 points from break-even:
   "Close to a coin flip" at 1R, "Close to break-even" at any other R. 5 to
   15 points: "Leans toward the target" or "Leans toward the stop". 15 or
   more: "Strongly toward" one of them. Costs come on top: always read the
   "After costs" line next to it. A coin flip before costs is a loser after.
7. **Below the verdict**, when it applies: a line when more than 40 % of the
   replays hit neither (the price at `--until` decides those), and the
   average R when its sign goes against the lean.

**The seed.** The draws come from Python's `random.Random(seed)`, seed 19 by
default. Same plan, same data, same seed: the same numbers, on any machine.
Say the seed with every result so the user can repeat it. Costs and quantity
never change the draws.

**5-minute bars only.** Yahoo keeps 60 days of 5-min bars but only about 7
days of 1-min bars, too few sessions for a fair pool. It refuses, in one
plain line, when there are fewer than 20 usable sessions, when the plan's day
is a weekend, an NSE holiday or the Muhurat evening, when the entry bar is not
in the data (wrong date, not closed yet, a future day), or when the plan does
not make sense (a stop above a buy's entry, an entry off the 5-minute grid).
A live in-progress bar is never used.

**The holiday list** is built in for 2026, and for 2027 only for the fixed
dates (Republic Day, Ambedkar Jayanti). Lunar-calendar holidays move: check it
against the NSE holiday circular every year, and put corrections in
`trader-in/holidays.json`. NSE has no early-close days. Diwali Laxmi Pujan
(2026-11-08, a Sunday) is a short Muhurat evening session, treated as closed.

## Steps

1. Make sure `trader-in/plan.json` is today's plan from `/trader-in-exit`. If
   there is none, run that first, or pass the plan as flags.
2. Run `timemachine.py run --write`. The plan's `flat_by` (15:10 by default)
   is where "neither" is measured, so it means still open when you would get
   out.
3. Tell the user, in this order: the four odds, the median and the 5 to 95
   range of the price at the end, the average R before and after costs, the
   history line, then the verdict line and any line under it exactly as
   printed. Say the seed.
4. If the verdict is a coin flip or close to break-even, say so plainly. Do
   not dress it up, and point out what costs do to it. If the history and the
   replays disagree, say that too.
5. Say once that this is built from the last 60 days and is not a prediction.
   Results, news, circuits and halts can do things those 60 days never did.
   Check `/trader-in-news` for the stock before going on.
6. If the user still wants the trade, hand off to `/trader-in-budget` to size
   it.

## Example: RELIANCE, Monday 2026-10-19

This is from the real 60 days of RELIANCE.NS 5-minute bars saved in the
test fixtures (fetched 2026-10-21), with a plan computed from that day's own
bars. The 15-minute opening range was 1207.30 to 1223.40. The 09:45 bar closed
above it at 1227.80: entry 1227.80 at 9:50 AM (bar 6), stop 1215.35 (the range
midpoint, rounded down to the tick), target 1240.25 (1R, risk 12.45 a share),
80 shares for the cost math.

```
10,000 replays of the rest of the session, 9:50 AM to 3:10 PM (64 five-minute bars), seed 19.
  target first   15.5 %
  stop first     16.7 %
  neither        67.8 %   still open at 3:10 PM
  green          48.1 %   target first, or above the entry at 3:10 PM
  Price at 3:10 PM: median 1227.38, 90 % of replays between 1213.09 and 1242.73.
  Average R: -0.026
  After costs (80 shares, NSE intraday): a round trip costs Rs 82.10 at the target (0.082R)
  and Rs 81.53 at the stop; average R -0.108, green 43.5 %.
History: the same rule on each of those 57 real sessions fired 27 times:
13 target, 11 stop, 3 neither. Average R +0.018 (-0.227 after costs).
Close to a coin flip: target first 15.5 % vs stop first 16.7 %.
67.8 % of the replays hit neither by 3:10 PM; the price at 3:10 PM decides those.
```

The replays came out close to a coin flip, and after Rs 82 of costs per round
trip the average is negative in both the replays and the history. That is the
honest answer for this setup, and it is what the user should hear before
`/trader-in-budget` sizes it. (A different stock, day or stop distance gives
different numbers: always use the tool's own output.)

## Rules

- Every number comes from the run. Never round a coin flip up into an edge.
- The verdict line and the lines under it are printed by the tool. Repeat
  them, do not rewrite them. Never judge a 2R or 3R plan by target first vs
  stop first alone: the verdict already weighs the target's R.
- Simulated odds are not predictions and not promises. Say it once, plainly.
- Free Yahoo data is unofficial and can lag, and Indian intraday data has
  gaps. Bars are 5-minute bars, checked bar by bar, never tick by tick and
  never real time.
- Always say the seed, so any run can be repeated.
- One plan per run. A changed entry, stop, target or date is a new run.

## What it never does

It never places an order, never sizes a position, never changes the plan,
and never calls a result a sure thing. It never prints a P&L or a profit.
It never uses a bar that has not closed yet, and never mixes the plan day's
bars into the pool. It does not model slippage, circuit freezes or a stock
being moved to a trade-for-trade segment.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-in-broker, and only when all three hold: trader-in-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- Intraday (MIS) day trades only. No F&O, no delivery, no margin or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
- Tax is the user's own business: intraday equity gains are taxed as speculative business income. Check with a CA.
