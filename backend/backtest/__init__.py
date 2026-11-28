"""No-lookahead backtester, corporate action adjustments, and empirical scenarios (Phase 5)."""

from backtest.adjustments import CorporateActionRecord, adjust_bars
from backtest.engine import BacktestResult, run_backtest, run_walk_forward
from backtest.scenarios import compute_scenarios

__all__ = [
    "BacktestResult",
    "CorporateActionRecord",
    "adjust_bars",
    "compute_scenarios",
    "run_backtest",
    "run_walk_forward",
]

