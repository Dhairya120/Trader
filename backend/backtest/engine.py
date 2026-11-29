"""Strict zero-lookahead backtester and walk-forward evaluator (Phase 5)."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from indicators.structure import analyze_structure
from indicators.ta import valid_bars
from ingest.candles import Bar
from market.session import IST
from risk.costs import CostSchedule, estimate_trade_charges
from risk.sizer import SizeRequest, size_position
from setups.engine import RiskConfigData, _evaluate_rule

SignalFn = Callable[[Sequence[Bar], str], tuple[str, Decimal, Decimal, list[str], str] | None]


@dataclass(frozen=True)
class BacktestTrade:
    direction: str
    entry_time: datetime
    exit_time: datetime
    entry_price: Decimal
    exit_price: Decimal
    stop_loss: Decimal
    target: Decimal
    quantity: int
    charges_inr: Decimal
    net_pnl_inr: Decimal
    regime: str
    exit_reason: str


@dataclass(frozen=True)
class BacktestResult:
    strategy: str
    style: str
    exchange: str
    tradingsymbol: str
    in_sample: bool
    sample_size: int
    min_sample_size: int
    verdict: str  # OK | INSUFFICIENT DATA
    profitable_claim_allowed: bool
    win_rate: Decimal | None
    avg_win: Decimal | None
    avg_loss: Decimal | None
    profit_factor: Decimal | None
    max_drawdown: Decimal
    sharpe: Decimal | None
    net_profit: Decimal
    adjustment_basis: str
    adjustment_warning: str | None
    costs_verified_on: str | None
    regime_stats: dict[str, dict]
    trades: list[BacktestTrade]


def run_backtest(
    *,
    bars: Sequence[Bar],
    strategy: str,
    style: str,
    exchange: str,
    tradingsymbol: str,
    risk_config: RiskConfigData,
    costs: CostSchedule,
    lot_size: int = 1,
    min_sample_size: int = 30,
    in_sample: bool = True,
    adjustment_basis: str = "unknown",
    signal_fn: SignalFn | None = None,
    warmup: int = 25,
    as_of_date: date | None = None,
) -> BacktestResult:
    """Execute bars sequentially with strict zero look-ahead.

    At bar `i`, signal evaluation receives ONLY `clean[:i + 1]`.
    Any generated signal fills at `clean[i + 1].open`.
    """
    clean = valid_bars(bars)
    evaluator = signal_fn or _evaluate_rule
    effective_as_of = as_of_date or datetime.now(IST).date()
    equity = risk_config.capital
    peak = equity
    max_dd = Decimal("0")
    trades: list[BacktestTrade] = []
    returns_pct: list[float] = []

    pending: tuple[str, Decimal, Decimal, Decimal, str] | None = None
    open_pos: tuple[str, datetime, Decimal, Decimal, Decimal, int, str] | None = None

    for i in range(len(clean)):
        bar = clean[i]
        bar_open = bar.open or Decimal("0")
        bar_high = bar.high or Decimal("0")
        bar_low = bar.low or Decimal("0")
        bar_close = bar.close or Decimal("0")

        # 1. Fill any pending signal from closed bar i-1 strictly at bar i's open
        if pending is not None and open_pos is None and bar_open > 0:
            direction, sig_entry, sig_stop, sig_target, regime = pending
            pending = None
            stop_dist = abs(sig_entry - sig_stop)
            fill_entry = bar_open
            fill_stop = (
                fill_entry - stop_dist if direction == "long" else fill_entry + stop_dist
            )
            fill_target = (
                fill_entry + stop_dist * Decimal("2.0")
                if direction == "long"
                else fill_entry - stop_dist * Decimal("2.0")
            )
            if fill_stop > 0 and fill_target > 0:
                sized = size_position(
                    SizeRequest(
                        entry=fill_entry,
                        stop=fill_stop,
                        side=direction,
                        capital=equity,
                        risk_pct=risk_config.risk_per_trade_pct / Decimal("100"),
                        risk_inr_cap=risk_config.risk_per_trade_inr,
                        lot_size=max(1, lot_size),
                        costs=costs,
                        freshness="LIVE",
                        target=fill_target,
                        min_reward_risk=risk_config.min_reward_risk,
                        style=style,
                        exchange=exchange,
                        as_of_date=effective_as_of,
                    )
                )
                if sized.rejected_reason is None and sized.quantity > 0:
                    open_pos = (
                        direction,
                        bar.open_time,
                        fill_entry,
                        fill_stop,
                        fill_target,
                        sized.quantity,
                        regime,
                    )

        # 2. Manage open position on bar i (stop checked conservatively before target)
        if open_pos is not None:
            direction, entry_time, fill_entry, fill_stop, fill_target, qty, regime = open_pos
            exit_price: Decimal | None = None
            exit_reason = ""
            if direction == "long":
                if bar_low <= fill_stop:
                    exit_price = min(bar_open, fill_stop)
                    exit_reason = "stop"
                elif bar_high >= fill_target:
                    exit_price = max(bar_open, fill_target)
                    exit_reason = "target"
            else:
                if bar_high >= fill_stop:
                    exit_price = max(bar_open, fill_stop)
                    exit_reason = "stop"
                elif bar_low <= fill_target:
                    exit_price = min(bar_open, fill_target)
                    exit_reason = "target"

            # Close remaining open trade on last bar
            if exit_price is None and i == len(clean) - 1:
                exit_price = bar_close
                exit_reason = "end_of_series"

            if exit_price is not None and exit_price > 0:
                sign = Decimal("1") if direction == "long" else Decimal("-1")
                gross = (exit_price - fill_entry) * Decimal(qty) * sign
                charges = estimate_trade_charges(
                    entry=fill_entry,
                    exit_price=exit_price,
                    quantity=qty,
                    style=style,
                    exchange=exchange,
                    costs=costs,
                    include_slippage=True,
                )
                net = (gross - charges).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                equity += net
                peak = max(peak, equity)
                dd = peak - equity
                max_dd = max(max_dd, dd)
                if equity > 0:
                    returns_pct.append(float(net / equity))
                trades.append(
                    BacktestTrade(
                        direction=direction,
                        entry_time=entry_time,
                        exit_time=bar.open_time,
                        entry_price=fill_entry,
                        exit_price=exit_price,
                        stop_loss=fill_stop,
                        target=fill_target,
                        quantity=qty,
                        charges_inr=charges,
                        net_pnl_inr=net,
                        regime=regime,
                        exit_reason=exit_reason,
                    )
                )
                open_pos = None

        # 3. Evaluate bar i strictly from prefix clean[:i + 1] (zero look-ahead)
        if open_pos is None and pending is None and i >= warmup and i < len(clean) - 1:
            prefix = clean[: i + 1]
            cand = evaluator(prefix, strategy)
            if cand is not None:
                direction, sig_entry, sig_stop, _reasons, _inv = cand
                stop_dist = abs(sig_entry - sig_stop)
                if stop_dist > 0:
                    sign = Decimal("1") if direction == "long" else Decimal("-1")
                    sig_target = sig_entry + sign * stop_dist * Decimal("2.0")
                    regime = _classify_regime(prefix)
                    pending = (direction, sig_entry, sig_stop, sig_target, regime)

    return _summarize_result(
        trades=trades,
        returns_pct=returns_pct,
        max_dd=max_dd,
        strategy=strategy,
        style=style,
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        in_sample=in_sample,
        min_sample_size=min_sample_size,
        adjustment_basis=adjustment_basis,
        costs=costs,
    )


def run_walk_forward(
    *,
    bars: Sequence[Bar],
    strategy: str,
    style: str,
    exchange: str,
    tradingsymbol: str,
    risk_config: RiskConfigData,
    costs: CostSchedule,
    lot_size: int = 1,
    min_sample_size: int = 30,
    split_ratio: float = 0.7,
    adjustment_basis: str = "unknown",
    signal_fn: SignalFn | None = None,
    as_of_date: date | None = None,
) -> dict[str, BacktestResult]:
    """Run in-sample and out-of-sample walk-forward validation."""
    clean = valid_bars(bars)
    cut = max(30, int(len(clean) * split_ratio))
    in_bars = clean[:cut]
    out_bars = clean[cut:]
    in_res = run_backtest(
        bars=in_bars,
        strategy=strategy,
        style=style,
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        risk_config=risk_config,
        costs=costs,
        lot_size=lot_size,
        min_sample_size=min_sample_size,
        in_sample=True,
        adjustment_basis=adjustment_basis,
        signal_fn=signal_fn,
        as_of_date=as_of_date,
    )
    out_res = run_backtest(
        bars=out_bars,
        strategy=strategy,
        style=style,
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        risk_config=risk_config,
        costs=costs,
        lot_size=lot_size,
        min_sample_size=min_sample_size,
        in_sample=False,
        adjustment_basis=adjustment_basis,
        signal_fn=signal_fn,
        as_of_date=as_of_date,
    )
    return {"in_sample": in_res, "out_of_sample": out_res}


def _classify_regime(bars: Sequence[Bar]) -> str:
    struct = analyze_structure(bars[-40:])
    if struct.volatility.get("is_unusual"):
        return "high_volatility"
    if struct.trend in {"bullish", "bearish", "sideways"}:
        return struct.trend
    return "sideways"


def _summarize_result(
    *,
    trades: list[BacktestTrade],
    returns_pct: list[float],
    max_dd: Decimal,
    strategy: str,
    style: str,
    exchange: str,
    tradingsymbol: str,
    in_sample: bool,
    min_sample_size: int,
    adjustment_basis: str,
    costs: CostSchedule,
) -> BacktestResult:
    n = len(trades)
    wins = [t.net_pnl_inr for t in trades if t.net_pnl_inr > 0]
    losses = [t.net_pnl_inr for t in trades if t.net_pnl_inr < 0]
    net_profit = sum((t.net_pnl_inr for t in trades), Decimal("0"))
    win_rate = (
        (Decimal(len(wins)) / Decimal(n) * Decimal("100")).quantize(Decimal("0.01"))
        if n > 0
        else None
    )
    avg_win = (
        (sum(wins, Decimal("0")) / Decimal(len(wins))).quantize(Decimal("0.01"))
        if wins
        else None
    )
    avg_loss = (
        (sum(losses, Decimal("0")) / Decimal(len(losses))).quantize(Decimal("0.01"))
        if losses
        else None
    )
    gross_win = sum(wins, Decimal("0"))
    gross_loss = abs(sum(losses, Decimal("0")))
    profit_factor = (
        (gross_win / gross_loss).quantize(Decimal("0.01"))
        if gross_loss > 0
        else None
    )

    sharpe: Decimal | None = None
    if len(returns_pct) >= 5:
        mean_r = sum(returns_pct) / len(returns_pct)
        var_r = sum((r - mean_r) ** 2 for r in returns_pct) / len(returns_pct)
        std_r = math.sqrt(var_r)
        if std_r > 0:
            sharpe = Decimal(f"{(mean_r / std_r * math.sqrt(len(returns_pct))):.2f}")

    regime_stats: dict[str, dict] = {}
    for trade in trades:
        bucket = regime_stats.setdefault(trade.regime, {"trades": 0, "wins": 0, "net_pnl": 0.0})
        bucket["trades"] += 1
        if trade.net_pnl_inr > 0:
            bucket["wins"] += 1
        bucket["net_pnl"] = round(bucket["net_pnl"] + float(trade.net_pnl_inr), 2)

    verdict = "OK" if n >= min_sample_size else "INSUFFICIENT DATA"
    profitable_allowed = n >= min_sample_size and net_profit > 0
    warning = (
        None
        if adjustment_basis == "adjusted"
        else f"adjustment_basis={adjustment_basis}: split/bonus adjustments unverified"
    )

    return BacktestResult(
        strategy=strategy,
        style=style,
        exchange=exchange,
        tradingsymbol=tradingsymbol,
        in_sample=in_sample,
        sample_size=n,
        min_sample_size=min_sample_size,
        verdict=verdict,
        profitable_claim_allowed=profitable_allowed,
        win_rate=win_rate,
        avg_win=avg_win,
        avg_loss=avg_loss,
        profit_factor=profit_factor,
        max_drawdown=max_dd.quantize(Decimal("0.01")),
        sharpe=sharpe,
        net_profit=net_profit.quantize(Decimal("0.01")),
        adjustment_basis=adjustment_basis,
        adjustment_warning=warning,
        costs_verified_on=costs.verified_on.isoformat() if costs.verified_on else None,
        regime_stats=regime_stats,
        trades=trades,
    )
