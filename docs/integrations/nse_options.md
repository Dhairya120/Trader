# NSE Options Exercise, Settlement & Pricing Conventions

> **Scope:** Research and mathematical analytics only (`Options Analytics — Math Only`). Not investment advice or an automated F&O execution system.

## 1. Exercise Style & Settlement Rules (NSE)
- **Exercise Style:** All NSE index options (`NIFTY`, `BANKNIFTY`, `FINNIFTY`, `MIDCPNIFTY`) and equity stock options are **European-style** (`CE` = Call European, `PE` = Put European). Early exercise prior to expiry is not permitted, which makes the **Black-Scholes-Merton (BSM)** European pricing framework structurally appropriate (subject to model assumptions).
- **Expiry Timestamp:** Contracts expire at **15:30:00 IST** (`Asia/Kolkata`) on the exchange-designated expiry trading day (adjusted backward to the preceding trading day when the nominal expiry falls on an NSE trading holiday).
- **Settlement:**
  - **Index Options:** Cash-settled in INR against the final settlement price (last 30-minute weighted average of the underlying index on expiry day).
  - **Stock Options:** Physically settled upon expiry for in-the-money (ITM) positions (delivery obligation applies; square-off/margin rules apply ahead of expiry).
- **BSE Sensex / Bankex Options:** Also European-style and cash-settled at 15:30 IST.

## 2. Black-Scholes-Merton (BSM) Assumptions & Conventions
- **Risk-Free Rate (`r`):** Configured in `config/options.yaml` (default `0.068` = 6.80% annualized, reflecting Indian 91-day T-Bill / MIBOR proxy). Continuous compounding is used in BSM.
- **Dividend Yield (`q`):** Configured in `config/options.yaml` (default `0.012` = 1.20% for broad index proxy, or `0.0` when pricing off futures/forward basis).
- **Time to Expiry (`T`):** Calendar-day basis (`days_to_expiry / 365.0`) by default (`day_count_basis: 365`). At `T <= 0`, option value collapses strictly to intrinsic value (`max(S - K, 0)` for CE, `max(K - S, 0)` for PE).
- **Greeks Scaling:**
  - `delta`: $\partial V / \partial S$ (per 1-point underlying move)
  - `gamma`: $\partial^2 V / \partial S^2$ (change in delta per 1-point underlying move)
  - `theta_per_day`: $(\partial V / \partial T) / 365$ (INR decay per calendar day)
  - `vega_per_1pct`: $(\partial V / \partial \sigma) / 100$ (INR change per +1% implied volatility)
  - `rho_per_1pct`: $(\partial V / \partial r) / 100$ (INR change per +1% interest rate)

## 3. Implied Volatility (IV) Solver
- Solved via **Newton-Raphson** with **Brent/bisection fallback** over `sigma in [1e-4, 5.0]` (0.01% to 500%).
- If `market_price` is below discounted intrinsic value (arbitrage violation) or `T <= 0` or `market_price <= 0`, IV returns `status = "UNAVAILABLE"` with an explicit reason — never fabricated.

## 4. Dual Greek Provenance
When a live provider (e.g., Kite Connect or NSE feed) supplies option Greeks alongside market quotes:
- `COMPUTED_BSM`: Greeks computed locally by our BSM engine from `(S, K, T, r, q, sigma)`.
- `PROVIDER`: Greeks supplied directly by the external data provider.
- `DUAL_COMPARE`: Both computed and provider Greeks are retained side-by-side with `delta_diff`, `iv_diff`, etc., so discrepancies (e.g., provider using futures vs spot, or different `r`/`q`) are transparent.

## 5. Mandatory Risk Disclosures
- **Time Decay (Theta):** Long options lose extrinsic value daily as expiry approaches; decay accelerates near expiry.
- **Open Interest (OI) & Max Pain Limits:** High OI / Max Pain levels are descriptive positioning snapshots, not guaranteed support/resistance or directional signals.
- **Model Limits:** BSM assumes constant volatility, log-normal returns, and frictionless hedging — real Indian F&O markets exhibit volatility skew, gap risk, and liquidity/impact costs.

