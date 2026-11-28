# Risk engine architecture

**Status:** Prompt 1 deliverable. The engine is built in Phase 4. This document fixes the design so Phase 4 does not invent a second one.  
**Rule:** pure functions. No LLM, no HTTP, no database inside the math. Callers load config and prices, call a function, and persist the result.

---

## 1. Placement

```
backend/risk/          decimal math only
config/costs.yaml      rates plus the URL and date they were checked against
```

`backend/risk` does not import `backend/ai`, `backend/providers`, or an HTTP library. `backend/ai` does not import `backend/risk`. It receives the engine's output only after a caller has copied the numbers into facts JSON.

Prices that reach the UI's setup card are columns on `trade_setups`, written by `backend/setups`, which calls `backend/risk`. They are not fields parsed out of an LLM response.

## 2. Inputs and outputs

```text
size_position(request) -> PositionSize
  request.entry            Decimal
  request.stop             Decimal
  request.side             long | short
  request.capital          Decimal
  request.risk_pct         Decimal          # of capital
  request.risk_inr_cap     Decimal | None   # hard rupee cap if set
  request.lot_size         int
  request.costs            CostSchedule
  request.avg_volume       Decimal | None
  request.liquidity_cap    Decimal          # fraction of avg volume, e.g. 0.01
  request.atr              Decimal | None

PositionSize
  quantity                 int               # 0 when rejected
  risk_per_unit            Decimal
  max_risk_amount          Decimal
  estimated_costs_per_unit Decimal
  max_loss_inr             Decimal
  rejected_reason          str | None
```

Formula, from the PRD:

```text
risk_per_unit   = abs(entry - stop) + estimated_costs_per_unit
max_risk_amount = min(capital * risk_pct, risk_inr_cap if set)
quantity        = floor(max_risk_amount / risk_per_unit / lot_size) * lot_size
```

`floor` is integer division toward zero on a positive quantity. Quantity is never negative. A rejection returns `quantity = 0` and a reason. It does not return a smaller "suggested" trade that breaks a rule, and it does not widen the stop.

Reward:risk for a single target:

```text
reward_per_unit = abs(target - entry) - estimated_costs_per_unit
reward_risk     = reward_per_unit / risk_per_unit
```

If `reward_risk` is below `min_reward_risk`, the setup is rejected. The stop and target stay what the setup rule computed.

## 3. Cost file

`config/costs.yaml` is the only place rates live. The engine refuses to size when `verified_on` is missing or older than `max_age_days`.

```yaml
verified_on: null          # ISO date. null => sizer returns rejected_reason
max_age_days: 180
source_url: ""             # official schedule that was read
notes: ""

brokerage:
  model: flat_inr          # flat_inr | pct_of_turnover
  per_order_inr: null
  pct: null

stt:
  delivery_sell_pct: null
  intraday_sell_pct: null
  # remaining statutory fields added only after the schedule is read

exchange_txn_pct: null
sebi_pct: null
gst_pct_on_taxable_charges: null
stamp_duty:
  delivery_buy_pct: null
  intraday_pct: null

slippage:
  bps: null                # applied on entry and on exit

liquidity:
  max_fraction_of_avg_volume: null
```

Phase 4 starts by reading the current Zerodha charge sheet and the exchange circulars, writing `docs/integrations/costs.md` with URLs and the date, then filling this file. Until that note exists, `verified_on` stays null and every sizer call returns `rejected_reason = "costs_unverified"`. Rates are not filled from memory in this document.

`estimated_costs_per_unit` is the sum of the per-unit components the verified file defines (brokerage spread across quantity, STT, transaction charges, GST, stamp, slippage). The function is table-tested with a fixture file so a charge-sheet change is a fixture change, not a silent edit inside the formula.

## 4. Checks the sizer always runs

| Condition | Result |
|---|---|
| `costs.verified_on` missing or stale | reject `costs_unverified` |
| `entry` or `stop` missing, zero, or negative | reject `bad_price` |
| Long and `stop >= entry`, or short and `stop <= entry` | reject `stop_on_wrong_side` |
| `risk_per_unit` is zero | reject `zero_risk` |
| Freshness of the price inputs is `STALE`, `UNAVAILABLE`, or `SIMULATED` | reject `data_not_live` (caller passes freshness in; the sizer does not fetch) |
| `reward_risk` below minimum | reject `rr_below_min` |
| Quantity after lot rounding is zero | reject `size_below_one_lot` |
| `avg_volume` present and quantity above the liquidity cap | reject `liquidity_cap` |
| ATR present and stop distance below a configured fraction of ATR | reject `stop_inside_noise` |

The ATR fraction is config (`stop_min_atr_multiple`), default left unset until Phase 4 so it is chosen with the rest of the owner's risk limits. Unset means the ATR check is skipped, not that a default from memory is applied.

Gap risk is a flag on the setup (`gap_risk: true`) when the stop is beyond the last bar's range in a way the rule defines, and when the instrument's recent open gaps exceed the stop distance. It does not move the stop. The UI shows the flag next to the setup. The exact gap rule is part of Phase 4 setup work; the risk module only receives a boolean the setup rule already decided, so the sizer stays free of candle scanning. That split keeps "never widen a stop" in one place: no function in `backend/risk` has a path that returns a farther stop.

Consecutive losses do not change quantity. The journal can show the streak. There is no multiplier after a loss and no anti-martingale path.

## 5. Daily-loss lockout

```mermaid
stateDiagram-v2
  [*] --> TRADING
  TRADING --> LOCKED_DAILY_LOSS: loss amount >= max_daily_loss
  TRADING --> LOCKED_MAX_TRADES: closed paper trades today >= max_trades
  LOCKED_DAILY_LOSS --> TRADING: IST date changes
  LOCKED_MAX_TRADES --> TRADING: IST date changes
```

- One row per IST `session_date` in `daily_risk_state`.
- The setup generator reads the row first. `LOCKED_DAILY_LOSS` or `LOCKED_MAX_TRADES` returns `NO_TRADE` with that reason. It does not call the sizer for an actionable card.
- A lock does not flatten a paper position and does not move its stop.
- Reset is the next IST calendar date, including weekends. A lock at 14:30 stays through post-close.
- The owner cannot click past the lock inside the app. Changing `max_daily_loss_inr` for a date that is already locked does not unlock that date.

**Open, not decided here.** Whether "loss amount" is realized paper P&L only, or realized plus open mark-to-market. Phase 4 needs the owner's answer (also listed in `docs/ARCHITECTURE.md`). The state machine takes a single `Decimal` either way.

## 6. Setup generator contract

`backend/setups` evaluates rule lists (opening-range breakout, VWAP breakout, and the rest of PRD §7). All conditions of a rule must pass. Otherwise the result is:

```text
status = NO_TRADE
no_trade_reason = "<which condition failed>"
```

No rule failure falls through to a different setup type in order to show a card. If none pass, the UI shows one line: `NO TRADE — Market conditions are not favorable.` plus the reasons.

Entry zone, stop, and T1/T2/T3 are computed from candles and levels inside the rule. The sizer then either accepts the quantity or rejects the setup. The LLM is not in this call chain.

Actionable setups are refused when session state is `UNKNOWN`, `CLOSED_WEEKEND`, `CLOSED_HOLIDAY`, or `POST_CLOSE`. `PRE_OPEN` can compute levels for display but cannot be `actionable` until `OPEN` or `SPECIAL_SESSION`, because the PRD's intraday rules are session rules. This is a design choice for Phase 4; object in review if pre-open should stay completely blank.

## 7. Test plan

Framework: pytest, table-driven, `Decimal` inputs. No network.

| Case | Expect |
|---|---|
| Entry 100, stop 98, capital 100000, risk 1%, costs 0.10 per unit, lot 1 | quantity = floor(1000 / 2.10) = 476 |
| Same, lot size 50 | quantity = 450 |
| Stop equal to entry | `zero_risk` or `stop_on_wrong_side`, quantity 0 |
| Long with stop above entry | `stop_on_wrong_side` |
| Risk amount smaller than one lot's risk | `size_below_one_lot` |
| Tiny price (entry 0.05, stop 0.04) | exact Decimal, no float dust |
| `verified_on` null | `costs_unverified` |
| `verified_on` older than `max_age_days` | `costs_unverified` |
| R:R 1.2 with minimum 1.5 | `rr_below_min`, stop unchanged |
| Freshness `STALE` | `data_not_live` |
| Freshness `SIMULATED` | `data_not_live` |
| Quantity above liquidity cap | `liquidity_cap` |
| Lockout state `LOCKED_DAILY_LOSS` | setup status `NO_TRADE`, sizer not required to "override" |
| Five losing trades then a new signal | quantity identical to the first trade's formula; no increase |
| Function that receives a farther stop than the rule's stop | no such function; a test imports `backend.risk` and fails if any public function's result stop is farther from entry than the request stop |

Backtest interaction (Phase 5, stated now so the engine's outputs stay usable):

- Signals fire on a closed bar and fill at the next bar's open or later.
- A test feeds a series where bar N+1 is the only profitable exit and fails if the engine reads it at bar N.
- Costs in the backtest are the same `CostSchedule` as the live sizer.
- Sample size below the configured minimum (PRD example: 30) stores stats but the report string is `INSUFFICIENT DATA`.

Property checks, still table-free where it is one example each:

- Quantity is a multiple of `lot_size`.
- `max_loss_inr` at the stop, including costs, is less than or equal to `max_risk_amount` plus one lot of rounding slack, and the slack is asserted explicitly.
- Same inputs called twice return equal results (no clock, no randomness).
