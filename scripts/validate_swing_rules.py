"""Run Stage E setup rule validation on NIFTY 50, NIFTY BANK, and SENSEX daily CSVs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from setups.validation import (
    evaluate_swing_rules_on_research_data,
    save_setup_validation_report,
)


def main() -> int:
    report = evaluate_swing_rules_on_research_data()
    out_path = save_setup_validation_report(report)
    print(f"Saved Stage E validation report -> {out_path}")
    print(json.dumps(report["summary"], indent=2))
    for row in report["swing_rules"]:
        print(
            f"- {row['setup_type']:20s} status={row['status']} n={row['oos_sample_size']} "
            f"wr={row['oos_win_rate_pct']}% pf={row['oos_profit_factor']} "
            f"dd={row['oos_max_drawdown_inr']} net={row['oos_net_pnl_after_costs_inr']} "
            f"exp_ci={row['oos_expectancy_ci_95']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

