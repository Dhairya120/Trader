"""
Kite Connect real-data smoke test.

Verifies, step by step, that your account can actually get exchange data:
  1. session / profile works
  2. instrument tokens for NIFTY 50, NIFTY BANK, SENSEX resolve (from Kite's
     own instrument dump -- tokens are never hard-coded)
  3. a quote snapshot (works outside market hours; shows last known values)
  4. historical candles (works outside market hours)
  5. live tick streaming over WebSocket (only produces ticks while the
     exchange is open)

Usage:
    python scripts/kite_login.py            # once per trading day
    python scripts/kite_smoke_test.py       # run checks 1-4, stream if market open
    python scripts/kite_smoke_test.py --stream-seconds 60
    python scripts/kite_smoke_test.py --force-stream   # stream even if closed
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from kiteconnect import KiteConnect, KiteTicker

load_dotenv()

IST = ZoneInfo("Asia/Kolkata")
API_KEY = os.getenv("KITE_API_KEY", "")
TOKEN_FILE = os.getenv("KITE_TOKEN_FILE", ".kite_token.json")

# (exchange, tradingsymbol) as they appear in Kite's instrument dump
TARGETS = [("NSE", "NIFTY 50"), ("NSE", "NIFTY BANK"), ("BSE", "SENSEX")]


def load_token() -> str:
    try:
        with open(TOKEN_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        sys.exit(f"{TOKEN_FILE} not found. Run: python scripts/kite_login.py")
    expires = datetime.fromisoformat(data["expires_at"])
    if datetime.now(IST) >= expires:
        sys.exit("Access token has expired (Kite resets at 6 AM IST). Run kite_login.py again.")
    return data["access_token"]


def market_phase(now: datetime) -> str:
    """Rough clock-only check. It does NOT know exchange holidays."""
    if now.weekday() >= 5:
        return "WEEKEND (closed)"
    t = now.time()
    if t < datetime.strptime("09:00", "%H:%M").time():
        return "BEFORE PRE-OPEN"
    if t < datetime.strptime("09:15", "%H:%M").time():
        return "PRE-OPEN"
    if t <= datetime.strptime("15:30", "%H:%M").time():
        return "REGULAR SESSION (unless today is an exchange holiday)"
    return "AFTER CLOSE"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stream-seconds", type=int, default=30)
    ap.add_argument("--force-stream", action="store_true")
    args = ap.parse_args()

    if not API_KEY:
        sys.exit("Missing KITE_API_KEY in .env")
    access_token = load_token()

    kite = KiteConnect(api_key=API_KEY)
    kite.set_access_token(access_token)
    now = datetime.now(IST)
    print(f"Now (IST): {now:%Y-%m-%d %H:%M:%S}  |  clock-based phase: {market_phase(now)}\n")

    # 1. Profile
    profile = kite.profile()
    print(f"[1] Session OK for user {profile.get('user_id')} ({profile.get('broker')})")

    # 2. Instrument tokens
    dumps = {ex: kite.instruments(ex) for ex in {t[0] for t in TARGETS}}
    tokens: dict[str, int] = {}
    for ex, sym in TARGETS:
        row = next((r for r in dumps[ex] if r["tradingsymbol"] == sym), None)
        if row is None:
            print(f"[2] NOT FOUND: {ex}:{sym} (symbol naming may have changed; inspect the dump)")
            continue
        tokens[f"{ex}:{sym}"] = row["instrument_token"]
    print(f"[2] Resolved tokens: {tokens}")
    if not tokens:
        return 1

    # 3. Quote snapshot
    quotes = kite.quote(list(tokens.keys()))
    print("[3] Quote snapshot (last known values; timestamps show how fresh they are):")
    for key, q in quotes.items():
        print(
            f"    {key:<18} last={q.get('last_price')}  "
            f"ohlc={q.get('ohlc')}  ts={q.get('timestamp')}"
        )

    # 4. Historical candles
    first_token = next(iter(tokens.values()))
    candles = kite.historical_data(
        first_token, now - timedelta(days=5), now, "5minute"
    )
    print(f"[4] Historical 5-minute candles for {next(iter(tokens))}: {len(candles)} bars")
    if candles:
        print(f"    first: {candles[0]}\n    last:  {candles[-1]}")

    # 5. Live ticks
    phase = market_phase(now)
    if not args.force_stream and not phase.startswith(("PRE-OPEN", "REGULAR")):
        print("\n[5] Skipping live stream: market appears closed. "
              "Run again during market hours (or use --force-stream).")
        return 0

    print(f"\n[5] Streaming live ticks for {args.stream_seconds}s ...")
    received = {"n": 0}
    ticker = KiteTicker(API_KEY, access_token)

    def on_connect(ws, _resp):
        ws.subscribe(list(tokens.values()))
        ws.set_mode(ws.MODE_FULL, list(tokens.values()))

    def on_ticks(_ws, ticks):
        for tk in ticks:
            received["n"] += 1
            ex_ts = tk.get("exchange_timestamp")
            lag = ""
            if isinstance(ex_ts, datetime):
                ex_ts = ex_ts if ex_ts.tzinfo else ex_ts.replace(tzinfo=IST)
                lag = f"  lag={(datetime.now(IST) - ex_ts).total_seconds():.1f}s"
            print(f"    token={tk['instrument_token']} ltp={tk.get('last_price')} ts={ex_ts}{lag}")

    def on_error(_ws, code, reason):
        print(f"    WebSocket error {code}: {reason}")

    def on_close(_ws, code, reason):
        print(f"    WebSocket closed {code}: {reason}")

    ticker.on_connect, ticker.on_ticks = on_connect, on_ticks
    ticker.on_error, ticker.on_close = on_error, on_close
    ticker.connect(threaded=True)
    time.sleep(args.stream_seconds)
    ticker.close()

    print(f"\nReceived {received['n']} ticks.")
    if received["n"] == 0:
        print("No ticks: market may be closed/holiday, or the app lacks live-data permission "
              "(Personal plan has no market data -- you need the paid Connect plan).")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
