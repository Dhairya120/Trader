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
