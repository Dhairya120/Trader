# Getting real-time Indian market data (Zerodha Kite Connect)

This is the setup path for real exchange data for personal use. Nothing here can be done for you: it needs your own Zerodha account and API credentials.

## What you need

- A **Zerodha trading account** with 2FA/TOTP set up.
- The **Kite Connect (paid) plan**: ₹500/month per API key at the time of writing. The free "Personal" plan has **no** live or historical market data. Confirm current pricing in the developer console before paying.
- Python 3.10+.

## Steps

### 1. Create the app
1. Go to `developers.kite.trade` and sign in with your Zerodha credentials.
2. Create a new app and choose the **Connect** plan (not Personal).
3. Set the **redirect URL** to exactly `http://127.0.0.1:5000/callback`. Leave the postback URL blank. The console UI may differ slightly; follow its prompts.
4. Copy the **API key** and **API secret**.

### 2. Configure your environment
```bash
cp .env.example .env
# edit .env and fill in KITE_API_KEY and KITE_API_SECRET
pip install kiteconnect python-dotenv
```
Never commit `.env`. It is already listed in `.gitignore`.

### 3. Log in (once per trading day)
```bash
python scripts/kite_login.py
```
A browser tab opens. Log in to Zerodha, complete 2FA, and the script captures the one-time token and saves a daily access token to `.kite_token.json`. The token expires around **6 AM IST the next day**, so repeat this each trading day. (Do not try to automate the 2FA step.)

### 4. Run the smoke test
```bash
python scripts/kite_smoke_test.py
```
It checks, in order: session, instrument tokens, quote snapshot, historical candles, then live ticks if the market is open.

### 5. Read the result

| Result | Meaning |
|---|---|
| Steps 1–4 pass, step 5 skipped | Credentials and data permission work. Streaming is only testable while the exchange is open. |
| Step 5 receives ticks with small `lag` | Real-time data works end to end. |
| No ticks during market hours | Check for a holiday and that the app is on the paid Connect plan. |
| `Invalid checksum` / 403 on login | Wrong API secret, expired `request_token` (use it within minutes), or a mismatched redirect URL. |
| `TokenException` later in the day | Token expired or was invalidated by a Kite web "logout from all devices". Log in again. |

### 6. Live streaming test
Run `python scripts/kite_smoke_test.py --stream-seconds 60` between **09:15 and 15:30 IST** on a trading day (pre-open begins 09:00). Compare the prices with your Kite terminal.

## Limits to know
- Up to 3 WebSocket connections per API key, up to 3,000 instruments per connection. Stay well below.
- Kite's FAQ says displaying or redistributing the data on external platforms breaches exchange data policies. Keep this app **private and single-user**.
- Static IP rules introduced in April 2026 are about **order placement**. This platform does not place orders, so they should not apply to data fetching. If your broker says otherwise, follow the broker.

## What this does not cover
Market breadth, FII/DII flows, global markets/commodities/USD-INR, news and fundamentals each need their own source. They are listed in `docs/PRD.md` §4 and will be handled in later phases. Until then those widgets must show `UNAVAILABLE`, not guesses.

---

## Research-Only Offline CSVs (`data/research/`) — UNOFFICIAL

> [!WARNING]
> **Research-only & unofficial:** The historical daily CSVs under `data/research/` (`NIFTY_50_daily.csv`, `NIFTY_BANK_daily.csv`, `INDIA_VIX_daily.csv`, `SENSEX_daily.csv`) were downloaded from Yahoo Finance's unofficial public v8 chart API strictly for offline walk-forward research (Gate 2 and Stage 2b). They are **never** served at runtime by the API or worker and must **not** be treated as exchange-grade truth.
>
> Documented gaps observed in the Yahoo files: `2025-02-01` (Saturday Budget session) present in `^NSEI` is null in `^NSEBANK`/`^INDIAVIX`/`^BSESN`; `^INDIAVIX` omits 5 open NSE weekdays (`2022-12-26`, `2024-01-01`, `2024-02-19`, `2025-01-01`, `2026-01-01`); `^BSESN` omits `2024-01-01`.

### Mandatory Re-Run Checklist on Official Broker / NSE Data Before Live Use
Before treating any Market Outlook probability, volatility estimate, or scorecard as live-eligible:
1. **Sync official broker/exchange candles:** Connect paid Kite Connect (`DATA_PROVIDER=kite`) and pull full `1d` and `15m` historical bars (`provider.historical(...)` / official NSE Bhavcopy & India VIX archives) into PostgreSQL `candles` with `source='kite'` and verified `reconciled_at` timestamps.
2. **Re-verify calendar & completeness:** Confirm zero omitted NSE/BSE trading sessions (including New Year's Day, Budget Saturday/Sunday special sessions, and Muhurat Trading) and zero US-holiday drops in `INDIA VIX`.
3. **Re-run Gate 2 & Stage 2b validation:** Execute the expanding-window walk-forward (`purge`, `embargo`) on the broker/NSE database candles for `pre_market` (`1d`), `next_session` (`1d`), `intraday` (`15m`, once sufficient 15m history is accumulated), and Stage 2b volatility (`abs_ret`, `hl_range`).
4. **Verify live PostgreSQL ledger & outcomes:** Confirm PostgreSQL 16 or newer (tested on 19; with TimescaleDB when available via `docker compose up -d`) is active, `outlook_forecasts` immutability triggers reject `UPDATE`/`DELETE`, paired baseline rows (`climatology`, `smoothed_persistence`) resolve against official reconciled `1d`/`15m` closes in `outlook_outcomes`, and `is_simulated=false` holds on every production row.
5. **Confirm edge gate:** Keep directional probabilities hidden from the main UI (`CONTEXT_ONLY` mode) unless forward non-simulated resolved outcomes reach `N >= 100` and beat both baselines cleanly.
