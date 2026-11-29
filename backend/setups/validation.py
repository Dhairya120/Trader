"""Stage E walk-forward validation and block-bootstrap gating for setup rules."""

from __future__ import annotations

import json
import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from backtest.engine import BacktestResult, BacktestTrade, run_walk_forward
from outlook.data_loader import load_research_csv
from risk.costs import CostSchedule, load_cost_schedule

from setups.engine import INTRADAY_SETUPS, SWING_SETUPS, RiskConfigData

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_VALIDATION_REPORT_PATH = ROOT / "config" / "setup_validation_report.json"

RESEARCH_SWING_UNIVERSE: tuple[tuple[str, str], ...] = (
    ("NIFTY 50", "NSE"),
    ("NIFTY BANK", "NSE"),
    ("SENSEX", "BSE"),
)


@dataclass(frozen=True)
class BootstrapCIResult:
    sample_size: int
    expectancy_inr: float | None
    expectancy_ci_95: list[float] | None
    win_rate_pct: float | None
    win_rate_ci_95: list[float] | None
    profit_factor: float | None
    profit_factor_ci_95: list[float] | None


def block_bootstrap_trade_cis(
    trades: Sequence[BacktestTrade],
    *,
    block_size: int = 5,
    n_resamples: int = 2000,
    seed: int = 42,
) -> BootstrapCIResult:
    """Compute moving block-bootstrap 95% CIs on chronologically ordered OOS trades."""
    ordered = sorted(trades, key=lambda t: t.entry_time)
    n = len(ordered)
    if n == 0:
        return BootstrapCIResult(
            sample_size=0,
            expectancy_inr=None,
            expectancy_ci_95=None,
            win_rate_pct=None,
            win_rate_ci_95=None,
            profit_factor=None,
            profit_factor_ci_95=None,
        )

    pnls = [float(t.net_pnl_inr) for t in ordered]
    obs_exp = round(sum(pnls) / n, 2)
    obs_wr = round(sum(1 for p in pnls if p > 0) / n * 100.0, 2)
    obs_pf = _compute_pf(pnls)

    if n < 2:
        return BootstrapCIResult(
            sample_size=n,
            expectancy_inr=obs_exp,
            expectancy_ci_95=[obs_exp, obs_exp],
            win_rate_pct=obs_wr,
            win_rate_ci_95=[obs_wr, obs_wr],
            profit_factor=obs_pf,
            profit_factor_ci_95=[obs_pf, obs_pf] if obs_pf is not None else None,
        )

    b_len = max(1, min(block_size, max(1, n // 4)))
    max_start = max(1, n - b_len + 1)
    rng = random.Random(seed)

    boot_exp: list[float] = []
    boot_wr: list[float] = []
    boot_pf: list[float] = []

    for _ in range(n_resamples):
        sample: list[float] = []
        while len(sample) < n:
            start = rng.randrange(max_start)
            sample.extend(pnls[start : start + b_len])
        sample = sample[:n]
        boot_exp.append(sum(sample) / n)
        boot_wr.append(sum(1 for p in sample if p > 0) / n * 100.0)
        pf = _compute_pf(sample)
        if pf is not None:
            boot_pf.append(pf)

    return BootstrapCIResult(
        sample_size=n,
        expectancy_inr=obs_exp,
        expectancy_ci_95=_ci_95(boot_exp),
        win_rate_pct=obs_wr,
        win_rate_ci_95=_ci_95(boot_wr),
        profit_factor=obs_pf,
        profit_factor_ci_95=_ci_95(boot_pf) if len(boot_pf) >= 20 else None,
    )


def evaluate_swing_rules_on_research_data(
    *,
    data_dir: Path | None = None,
    costs: CostSchedule | None = None,
    risk_config: RiskConfigData | None = None,
    split_ratio: float = 0.7,
    min_sample_size: int = 30,
    bootstrap_resamples: int = 2000,
    block_size: int = 5,
    seed: int = 42,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Run zero-lookahead walk-forward evaluation for all SWING_SETUPS across research indices."""
    cost_sched = costs or load_cost_schedule(ROOT / "config" / "costs.yaml")
    risk_cfg = risk_config or RiskConfigData()
    eval_date = as_of_date or cost_sched.verified_on or date(2026, 11, 28)

    loaded: list[tuple[str, str, list, str, list[str]]] = []
    for sym, exch in RESEARCH_SWING_UNIVERSE:
        res = load_research_csv(
            sym,
            data_dir=data_dir,
            strict_holidays=False,
            require_metadata=True,
        )
        loaded.append(
            (
                sym,
                exch,
                res.bars,
                (
                    f"{res.date_range[0].isoformat()}..{res.date_range[1].isoformat()} "
                    f"({res.row_count} bars)"
                ),
                list(res.warnings),
            )
        )

    swing_reports: list[dict[str, Any]] = []
    for rule in SWING_SETUPS:
        per_instrument: list[dict[str, Any]] = []
        all_oos_trades: list[BacktestTrade] = []
        all_is_trades: list[BacktestTrade] = []
        oos_max_dd = 0.0

        for sym, exch, bars, span_desc, _warnings in loaded:
            wf = run_walk_forward(
                bars=bars,
                strategy=rule,
                style="swing",
                exchange=exch,
                tradingsymbol=sym,
                risk_config=risk_cfg,
                costs=cost_sched,
                min_sample_size=min_sample_size,
                split_ratio=split_ratio,
                adjustment_basis="unadjusted_index_research_csv",
                as_of_date=eval_date,
            )
            is_res: BacktestResult = wf["in_sample"]
            oos_res: BacktestResult = wf["out_of_sample"]
            all_is_trades.extend(is_res.trades)
            all_oos_trades.extend(oos_res.trades)
            oos_max_dd = max(oos_max_dd, float(oos_res.max_drawdown))
            per_instrument.append(
                {
                    "exchange": exch,
                    "tradingsymbol": sym,
                    "span": span_desc,
                    "in_sample_trades": is_res.sample_size,
                    "in_sample_net_pnl_inr": float(is_res.net_profit),
                    "oos_trades": oos_res.sample_size,
                    "oos_win_rate_pct": (
                        float(oos_res.win_rate) if oos_res.win_rate is not None else None
                    ),
                    "oos_profit_factor": (
                        float(oos_res.profit_factor) if oos_res.profit_factor is not None else None
                    ),
                    "oos_max_drawdown_inr": float(oos_res.max_drawdown),
                    "oos_net_pnl_inr": float(oos_res.net_profit),
                }
            )

        pooled_ci = block_bootstrap_trade_cis(
            all_oos_trades,
            block_size=block_size,
            n_resamples=bootstrap_resamples,
            seed=seed,
        )
        net_pnl_total = round(sum(float(t.net_pnl_inr) for t in all_oos_trades), 2)
        pooled_dd = max(oos_max_dd, _chronological_drawdown(all_oos_trades))
        status, enabled, reason = _classify_swing_rule(
            pooled_ci,
            min_sample_size=min_sample_size,
        )
        swing_reports.append(
            {
                "style": "swing",
                "setup_type": rule,
                "status": status,
                "enabled": enabled,
                "reason": reason,
                "in_sample_sample_size": len(all_is_trades),
                "oos_sample_size": pooled_ci.sample_size,
                "min_sample_size": min_sample_size,
                "oos_win_rate_pct": pooled_ci.win_rate_pct,
                "oos_win_rate_ci_95": pooled_ci.win_rate_ci_95,
                "oos_profit_factor": pooled_ci.profit_factor,
                "oos_profit_factor_ci_95": pooled_ci.profit_factor_ci_95,
                "oos_max_drawdown_inr": round(pooled_dd, 2),
                "oos_net_pnl_after_costs_inr": net_pnl_total,
                "oos_expectancy_inr": pooled_ci.expectancy_inr,
                "oos_expectancy_ci_95": pooled_ci.expectancy_ci_95,
                "per_instrument": per_instrument,
            }
        )

    intraday_reports = [
        {
            "style": "intraday",
            "setup_type": rule,
            "status": "NOT VERIFIED",
            "enabled": True,
            "reason": (
                "Real intraday history unavailable (awaiting Groww API key ~3m intraday bars)."
            ),
            "oos_sample_size": 0,
            "min_sample_size": min_sample_size,
        }
        for rule in INTRADAY_SETUPS
    ]

    disabled_count = sum(1 for r in swing_reports if r["status"] == "RULE_DISABLED_UNPROVEN")
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "data_source_notice": (
            "Evaluated on unofficial data/research/ daily CSVs (NIFTY 50, NIFTY BANK, SENSEX) "
            "with full config/costs.yaml statutory charges + 5 bps slippage and next-bar open fill."
        ),
        "walk_forward_split_ratio": split_ratio,
        "min_sample_size": min_sample_size,
        "bootstrap_resamples": bootstrap_resamples,
        "block_size": block_size,
        "costs_verified_on": cost_sched.verified_on.isoformat() if cost_sched.verified_on else None,
        "slippage_bps": str(cost_sched.slippage_bps),
        "instruments": [
            {"tradingsymbol": sym, "exchange": ex, "span": span, "warnings": warns}
            for sym, ex, _, span, warns in loaded
        ],
        "swing_rules": swing_reports,
        "intraday_rules": intraday_reports,
        "summary": {
            "swing_total": len(swing_reports),
            "swing_enabled": len(swing_reports) - disabled_count,
            "swing_disabled_unproven": disabled_count,
            "intraday_not_verified": len(intraday_reports),
        },
    }


def save_setup_validation_report(
    report: dict[str, Any],
    path: Path | None = None,
) -> Path:
    out_path = path or DEFAULT_VALIDATION_REPORT_PATH
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return out_path


def load_setup_validation_report(path: Path | None = None) -> dict[str, Any] | None:
    src = path or DEFAULT_VALIDATION_REPORT_PATH
    if not src.exists():
        return None
    try:
        return json.loads(src.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def get_rule_validation_entry(
    style: str,
    setup_type: str,
    *,
    report: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    rep = report if report is not None else load_setup_validation_report()
    if rep is None:
        return None
    bucket = rep.get("swing_rules" if style == "swing" else "intraday_rules") or []
    for item in bucket:
        if item.get("setup_type") == setup_type:
            return dict(item)
    return None


def _classify_swing_rule(
    ci: BootstrapCIResult,
    *,
    min_sample_size: int,
) -> tuple[str, bool, str]:
    if ci.sample_size < min_sample_size:
        return (
            "RULE_DISABLED_UNPROVEN",
            False,
            f"OOS sample size {ci.sample_size} < required {min_sample_size}",
        )
    if ci.expectancy_ci_95 is None or ci.expectancy_ci_95[0] <= 0.0:
        return (
            "RULE_DISABLED_UNPROVEN",
            False,
            (
                f"OOS 95% block-bootstrap expectancy CI {ci.expectancy_ci_95} "
                "includes zero or negative expectancy after costs"
            ),
        )
    return (
        "VERIFIED_EDGE",
        True,
        f"OOS sample {ci.sample_size} >= {min_sample_size} and 95% CI {ci.expectancy_ci_95} > 0",
    )


def _compute_pf(pnls: Sequence[float]) -> float | None:
    gross_win = sum(p for p in pnls if p > 0)
    gross_loss = abs(sum(p for p in pnls if p < 0))
    if gross_loss == 0:
        return None
    return round(gross_win / gross_loss, 3)


def _ci_95(values: Sequence[float]) -> list[float]:
    if not values:
        return [0.0, 0.0]
    ordered = sorted(values)
    lo = ordered[int(0.025 * len(ordered))]
    hi = ordered[min(len(ordered) - 1, int(0.975 * len(ordered)))]
    return [round(lo, 2), round(hi, 2)]


def _chronological_drawdown(trades: Sequence[BacktestTrade]) -> float:
    equity = 100000.0
    peak = equity
    max_dd = 0.0
    for t in sorted(trades, key=lambda x: x.exit_time):
        equity += float(t.net_pnl_inr)
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return round(max_dd, 2)
