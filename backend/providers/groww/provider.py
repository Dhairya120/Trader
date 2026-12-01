"""Groww Trade API adapter. This is the only module that talks to Groww."""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import threading
import time
import zlib
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from market.session import IST

from providers.base import (
    CandleRecord,
    InstrumentRecord,
    ProviderStatus,
    QuoteCallback,
    QuoteRecord,
)
from providers.capabilities import ProviderCapabilityDescriptor, get_capability_descriptor
from providers.session_state import ProviderSessionState, evaluate_provider_session_state

log = logging.getLogger(__name__)

_GROWW_BASE_URL = "https://api.groww.in/v1"
_GROWW_INSTRUMENTS_CSV = "https://growwapi-assets.groww.in/instruments/instrument.csv"

# Map terminal index names -> Groww trading symbols
_SYMBOL_TO_GROWW: dict[tuple[str, str], tuple[str, str]] = {
    ("NSE", "NIFTY 50"): ("CASH", "NIFTY"),
    ("NSE", "NIFTY BANK"): ("CASH", "BANKNIFTY"),
    ("NSE", "NIFTY FIN SERVICE"): ("CASH", "FINNIFTY"),
    ("NSE", "NIFTY MIDCAP 100"): ("CASH", "MIDCPNIFTY"),
    ("NSE", "NIFTY SMLCAP 100"): ("CASH", "SMLCAP100"),
    ("NSE", "NIFTY IT"): ("CASH", "CNXIT"),
    ("NSE", "NIFTY AUTO"): ("CASH", "CNXAUTO"),
    ("NSE", "NIFTY PHARMA"): ("CASH", "CNXPHARMA"),
    ("NSE", "NIFTY FMCG"): ("CASH", "CNXFMCG"),
    ("NSE", "NIFTY METAL"): ("CASH", "CNXMETAL"),
    ("NSE", "NIFTY ENERGY"): ("CASH", "CNXENERGY"),
    ("NSE", "INDIA VIX"): ("CASH", "INDIAVIX"),
    ("BSE", "SENSEX"): ("CASH", "SENSEX"),
}

_INTERVAL_MINUTES: dict[str, int] = {
    "1m": 1,
    "minute": 1,
    "3m": 3,
    "3minute": 3,
    "5m": 5,
    "5minute": 5,
    "10m": 10,
    "10minute": 10,
    "15m": 15,
    "15minute": 15,
    "30m": 30,
    "30minute": 30,
    "1h": 60,
    "60minute": 60,
    "4h": 240,
    "1d": 1440,
    "day": 1440,
}

# Fallback seed instruments when CSV download is unavailable
_SEED_INSTRUMENTS: tuple[tuple[str, str, str, str, str], ...] = (
    ("NSE", "NIFTY 50", "NIFTY 50", "EQ", "INDICES"),
    ("NSE", "NIFTY BANK", "NIFTY BANK", "EQ", "INDICES"),
    ("NSE", "NIFTY FIN SERVICE", "NIFTY FIN SERVICE", "EQ", "INDICES"),
    ("NSE", "INDIA VIX", "INDIA VIX", "EQ", "INDICES"),
    ("BSE", "SENSEX", "BSE SENSEX", "EQ", "INDICES"),
    ("NSE", "RELIANCE", "Reliance Industries Ltd", "EQ", "NSE"),
    ("NSE", "TCS", "Tata Consultancy Services Ltd", "EQ", "NSE"),
    ("NSE", "HDFCBANK", "HDFC Bank Ltd", "EQ", "NSE"),
    ("NSE", "INFY", "Infosys Ltd", "EQ", "NSE"),
    ("NSE", "ICICIBANK", "ICICI Bank Ltd", "EQ", "NSE"),
    ("NSE", "SBIN", "State Bank of India", "EQ", "NSE"),
)


def _stable_token(exchange: str, tradingsymbol: str) -> int:
    key = f"{exchange.upper()}:{tradingsymbol.upper()}".encode()
    return (zlib.crc32(key) & 0x7FFFFFFF) or 1


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _next_midnight_ist(now: datetime | None = None) -> datetime:
    cur = (now or datetime.now(IST)).astimezone(IST)
    tomorrow = cur.date() + timedelta(days=1)
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day, 0, 5, tzinfo=IST)


class _RateLimiter:
    def __init__(self, calls_per_second: float) -> None:
        self._interval = 1.0 / max(calls_per_second, 0.1)
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            remaining = self._interval - (now - self._last)
            if remaining > 0:
                time.sleep(remaining)
            self._last = time.monotonic()


class GrowwProvider:
    """Groww Trade API adapter implementing MarketDataProvider."""

    name = "groww"

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        access_token: str | None = None,
        expires_at: datetime | None = None,
        on_session_invalid: Callable[[], None] | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.api_key = api_key.strip()
        self.api_secret = api_secret.strip()
        self.access_token = access_token.strip() if access_token else None
        self.expires_at = expires_at
        self.on_session_invalid = on_session_invalid
        self.last_error: str | None = None
        self._client = http_client or httpx.Client(timeout=15.0)
        self._limiter = _RateLimiter(4.0)
        self._token_map: dict[int, tuple[str, str, str]] = {}
        self._quote_cache: dict[tuple[str, str], tuple[float, QuoteRecord]] = {}
        self._chain_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
        self._rate_limit_until = 0.0
        self._seed_default_tokens()

    def _seed_default_tokens(self) -> None:
        for ex, sym, _name, _itype, _seg in _SEED_INSTRUMENTS:
            tok = _stable_token(ex, sym)
            seg, groww_sym = _SYMBOL_TO_GROWW.get((ex, sym), ("CASH", sym))
            self._token_map[tok] = (ex, seg, groww_sym)

    def volatility_index_symbol(self) -> tuple[str, str] | None:
        return ("NSE", "INDIA VIX")

    def capabilities(self) -> ProviderCapabilityDescriptor:
        if not self.api_key or (not self.api_secret and not self.access_token):
            return get_capability_descriptor("unconfigured")
        return get_capability_descriptor("groww")

    def status(self, now: datetime | None = None) -> ProviderStatus:
        cur = (now or datetime.now(IST)).astimezone(IST)
        has_creds = bool(self.api_key and (self.api_secret or self.access_token))
        state = evaluate_provider_session_state(
            has_credentials=has_creds,
            has_token=bool(self.access_token),
            expires_at=self.expires_at,
            last_error=self.last_error,
            now=cur,
            requires_login=True,
        )
        if state == ProviderSessionState.NOT_CONFIGURED:
            return ProviderStatus(
                self.name,
                False,
                "Groww API credentials not configured. Add GROWW_API_KEY & GROWW_API_SECRET.",
                last_error=self.last_error,
                session_state=state.value,
            )
        if state == ProviderSessionState.ERROR:
            return ProviderStatus(
                self.name,
                False,
                self.last_error or "Groww API session error — check API key/secret or token.",
                self.expires_at,
                last_error=self.last_error,
                session_state=state.value,
            )
        if state in {ProviderSessionState.LOGGED_OUT, ProviderSessionState.EXPIRED}:
            return ProviderStatus(
                self.name,
                False,
                "Groww access token missing or expired — refresh session.",
                self.expires_at,
                last_error=self.last_error,
                session_state=state.value,
            )
        return ProviderStatus(
            self.name,
            True,
            "connected",
            self.expires_at,
            session_state=state.value,
        )

    def authenticate(self, now: datetime | None = None) -> tuple[str, datetime]:
        """Exchange Groww API key + secret (SHA-256 checksum) for a daily access token."""
        if not self.api_key or not self.api_secret:
            raise RuntimeError("GROWW_API_KEY and GROWW_API_SECRET are required to generate token.")
        epoch_str = str(int(time.time()))
        checksum = hashlib.sha256(f"{self.api_secret}{epoch_str}".encode()).hexdigest()
        res = self._client.post(
            f"{_GROWW_BASE_URL}/token/api/access",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-API-VERSION": "1.0",
            },
            json={
                "key_type": "approval",
                "checksum": checksum,
                "timestamp": epoch_str,
            },
        )
        res.raise_for_status()
        body = res.json()
        payload = body.get("payload") if isinstance(body.get("payload"), dict) else body
        token = str(payload.get("token") or payload.get("access_token") or "").strip()
        if not token:
            raise RuntimeError(f"Groww token endpoint returned no token: {body}")
        expiry = _next_midnight_ist(now)
        self.access_token = token
        self.expires_at = expiry
        self.last_error = None
        return token, expiry

    def _headers(self) -> dict[str, str]:
        if not self.access_token and self.api_key and self.api_secret:
            self.authenticate()
        if not self.access_token:
            raise RuntimeError("Groww access token is not available.")
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
            "X-API-VERSION": "1.0",
        }

    def _handle_http_error(self, exc: Exception) -> None:
        if isinstance(exc, httpx.HTTPStatusError):
            code = exc.response.status_code
            if code in (401, 403):
                self.access_token = None
                self.last_error = f"Groww auth failed ({code})"
                if self.on_session_invalid is not None:
                    self.on_session_invalid()
                return
            if code == 429:
                self._rate_limit_until = time.monotonic() + 5.0
                return
        self.last_error = str(exc)

    def instruments(self) -> list[InstrumentRecord]:
        records: list[InstrumentRecord] = []
        seen: set[tuple[str, str]] = set()

        for ex, sym, name, itype, seg in _SEED_INSTRUMENTS:
            tok = _stable_token(ex, sym)
            groww_seg, groww_sym = _SYMBOL_TO_GROWW.get((ex, sym), ("CASH", sym))
            self._token_map[tok] = (ex, groww_seg, groww_sym)
            seen.add((ex, sym))
            records.append(
                InstrumentRecord(
                    exchange=ex,
                    tradingsymbol=sym,
                    name=name,
                    instrument_token=tok,
                    exchange_token=str(tok),
                    instrument_type=itype,
                    segment=seg,
                    tick_size=Decimal("0.05"),
                    lot_size=1,
                )
            )

        try:
            res = self._client.get(_GROWW_INSTRUMENTS_CSV)
            if res.status_code == 200 and res.text:
                reader = csv.DictReader(io.StringIO(res.text))
                for row in reader:
                    ex = str(row.get("exchange") or "").strip().upper()
                    sym = str(row.get("trading_symbol") or row.get("tradingsymbol") or "").strip()
                    seg = str(row.get("segment") or "CASH").strip().upper()
                    if ex not in ("NSE", "BSE") or not sym or seg not in ("CASH", "FNO"):
                        continue
                    if (ex, sym) in seen:
                        continue
                    seen.add((ex, sym))
                    raw_tok = row.get("exchange_token") or row.get("instrument_token")
                    try:
                        tok = int(raw_tok) if raw_tok else _stable_token(ex, sym)
                    except (ValueError, TypeError):
                        tok = _stable_token(ex, sym)
                    self._token_map[tok] = (ex, seg, sym)
                    records.append(
                        InstrumentRecord(
                            exchange=ex,
                            tradingsymbol=sym,
                            name=str(row.get("name") or sym),
                            instrument_token=tok,
                            exchange_token=str(tok),
                            instrument_type=str(row.get("instrument_type") or "EQ"),
                            segment=seg,
                            tick_size=_dec(row.get("tick_size")) or Decimal("0.05"),
                            lot_size=int(row.get("lot_size") or 1),
                        )
                    )
                    if len(records) >= 5000:
                        break
        except Exception as exc:
            log.warning("Groww instruments CSV fetch failed (using seed list): %s", exc)

        return records

    def quotes(self, keys: list[tuple[str, str]]) -> list[QuoteRecord]:
        if not keys:
            return []
        now = datetime.now(IST)
        mono = time.monotonic()

        # Return cached quotes if fresh (< 3s) or inside 429 backoff window
        cached_out: list[QuoteRecord] = []
        missing: list[tuple[str, str]] = []
        for ex, sym in keys:
            k = (ex.strip().upper(), sym.strip().upper())
            hit = self._quote_cache.get(k)
            if hit is not None and (mono - hit[0] < 3.0 or mono < self._rate_limit_until):
                cached_out.append(hit[1])
            else:
                missing.append(k)

        if not missing:
            return cached_out

        # Batch fetch via /v1/live-data/ltp + /v1/live-data/ohlc when > 1 symbol to avoid 429
        if len(missing) > 1:
            batch_out = self._quotes_batch(missing, now, mono)
            if batch_out:
                by_key = {(q.exchange, q.tradingsymbol): q for q in cached_out + batch_out}
                return [
                    by_key[(ex.strip().upper(), sym.strip().upper())]
                    for ex, sym in keys
                    if (ex.strip().upper(), sym.strip().upper()) in by_key
                ]

        out = list(cached_out)
        for ex_clean, sym_clean in missing:
            seg, groww_sym = _SYMBOL_TO_GROWW.get((ex_clean, sym_clean), ("CASH", sym_clean))
            tok = _stable_token(ex_clean, sym_clean)
            try:
                self._limiter.wait()
                res = self._client.get(
                    f"{_GROWW_BASE_URL}/live-data/quote",
                    headers=self._headers(),
                    params={
                        "exchange": ex_clean,
                        "segment": seg,
                        "trading_symbol": groww_sym,
                    },
                )
                res.raise_for_status()
                body = res.json()
                q = body.get("payload") if isinstance(body.get("payload"), dict) else body
                ohlc = q.get("ohlc") if isinstance(q.get("ohlc"), dict) else {}
                ltp = _dec(q.get("last_price") or q.get("ltp"))
                prev_close = _dec(ohlc.get("close") or q.get("prev_close") or q.get("close"))
                ts_raw = q.get("last_trade_time") or q.get("timestamp")
                ex_ts: datetime | None = None
                if isinstance(ts_raw, (int, float)) and ts_raw > 0:
                    ex_ts = datetime.fromtimestamp(float(ts_raw), tz=IST)
                elif isinstance(ts_raw, str) and ts_raw.strip():
                    try:
                        parsed_ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                        ex_ts = parsed_ts.astimezone(IST)
                    except ValueError:
                        ex_ts = now
                rec = QuoteRecord(
                    exchange=ex_clean,
                    tradingsymbol=sym_clean,
                    instrument_token=tok,
                    last_price=ltp,
                    open=_dec(ohlc.get("open") or q.get("open")),
                    high=_dec(ohlc.get("high") or q.get("high")),
                    low=_dec(ohlc.get("low") or q.get("low")),
                    prev_close=prev_close,
                    volume=_dec(q.get("volume")),
                    source="groww",
                    exchange_timestamp=ex_ts or now,
                    received_at=now,
                )
                self._quote_cache[(ex_clean, sym_clean)] = (time.monotonic(), rec)
                out.append(rec)
                self.last_error = None
            except Exception as exc:
                self._handle_http_error(exc)
                hit = self._quote_cache.get((ex_clean, sym_clean))
                if hit is not None:
                    out.append(hit[1])
                log.warning("Groww quote failed for %s:%s: %s", ex_clean, sym_clean, exc)
        return out

    def _quotes_batch(
        self,
        keys: list[tuple[str, str]],
        now: datetime,
        mono: float,
    ) -> list[QuoteRecord]:
        """Batch up to 50 instruments per segment using /v1/live-data/ltp and /ohlc."""
        by_seg: dict[str, list[tuple[str, str, str]]] = {}
        for ex_clean, sym_clean in keys:
            seg, groww_sym = _SYMBOL_TO_GROWW.get((ex_clean, sym_clean), ("CASH", sym_clean))
            by_seg.setdefault(seg, []).append((ex_clean, sym_clean, f"{ex_clean}_{groww_sym}"))

        results: list[QuoteRecord] = []
        for seg, items in by_seg.items():
            for i in range(0, len(items), 50):
                chunk = items[i : i + 50]
                ex_syms = ",".join(item[2] for item in chunk)
                try:
                    self._limiter.wait()
                    ltp_res = self._client.get(
                        f"{_GROWW_BASE_URL}/live-data/ltp",
                        headers=self._headers(),
                        params={"segment": seg, "exchange_symbols": ex_syms},
                    )
                    ltp_res.raise_for_status()
                    ltp_body = ltp_res.json()
                    ltp_map = (
                        ltp_body.get("payload")
                        if isinstance(ltp_body.get("payload"), dict)
                        else ltp_body
                    )

                    ohlc_map: dict[str, Any] = {}
                    try:
                        self._limiter.wait()
                        ohlc_res = self._client.get(
                            f"{_GROWW_BASE_URL}/live-data/ohlc",
                            headers=self._headers(),
                            params={"segment": seg, "exchange_symbols": ex_syms},
                        )
                        if ohlc_res.status_code == 200:
                            ohlc_body = ohlc_res.json()
                            ohlc_map = (
                                ohlc_body.get("payload")
                                if isinstance(ohlc_body.get("payload"), dict)
                                else ohlc_body
                            )
                    except Exception:
                        pass

                    for ex_clean, sym_clean, g_key in chunk:
                        ltp = _dec(ltp_map.get(g_key))
                        if ltp is None:
                            continue
                        ohlc = ohlc_map.get(g_key) if isinstance(ohlc_map.get(g_key), dict) else {}
                        rec = QuoteRecord(
                            exchange=ex_clean,
                            tradingsymbol=sym_clean,
                            instrument_token=_stable_token(ex_clean, sym_clean),
                            last_price=ltp,
                            open=_dec(ohlc.get("open")),
                            high=_dec(ohlc.get("high")),
                            low=_dec(ohlc.get("low")),
                            prev_close=_dec(ohlc.get("close")),
                            volume=None,
                            source="groww",
                            exchange_timestamp=now,
                            received_at=now,
                        )
                        self._quote_cache[(ex_clean, sym_clean)] = (mono, rec)
                        results.append(rec)
                    self.last_error = None
                except Exception as exc:
                    self._handle_http_error(exc)
                    log.warning("Groww batch quotes failed (%s): %s", seg, exc)
        return results

    def historical(
        self,
        instrument_token: int,
        start: datetime,
        end: datetime,
        interval: str,
    ) -> list[CandleRecord]:
        target = self._token_map.get(instrument_token)
        if target is None:
            return []
        ex_clean, seg, groww_sym = target
        mins = _INTERVAL_MINUTES.get(interval, 5)
        start_ist = start.astimezone(IST) if start.tzinfo else start.replace(tzinfo=IST)
        end_ist = end.astimezone(IST) if end.tzinfo else end.replace(tzinfo=IST)

        try:
            self._limiter.wait()
            res = self._client.get(
                f"{_GROWW_BASE_URL}/historical/candle/range",
                headers=self._headers(),
                params={
                    "exchange": ex_clean,
                    "segment": seg,
                    "trading_symbol": groww_sym,
                    "start_time": start_ist.strftime("%Y-%m-%d %H:%M:%S"),
                    "end_time": end_ist.strftime("%Y-%m-%d %H:%M:%S"),
                    "interval_in_minutes": mins,
                },
            )
            res.raise_for_status()
            body = res.json()
            payload = body.get("payload") if isinstance(body.get("payload"), dict) else body
            raw_candles = payload.get("candles") or []
            out: list[CandleRecord] = []
            for row in raw_candles:
                if not isinstance(row, (list, tuple)) or len(row) < 5:
                    continue
                ts_val = row[0]
                if isinstance(ts_val, (int, float)):
                    open_dt = datetime.fromtimestamp(float(ts_val), tz=IST)
                else:
                    open_dt = datetime.fromisoformat(str(ts_val)).astimezone(IST)
                out.append(
                    CandleRecord(
                        open_time=open_dt,
                        open=_dec(row[1]),
                        high=_dec(row[2]),
                        low=_dec(row[3]),
                        close=_dec(row[4]),
                        volume=_dec(row[5]) if len(row) > 5 else None,
                        source="groww",
                    )
                )
            self.last_error = None
            return out
        except Exception as exc:
            self._handle_http_error(exc)
            log.warning("Groww historical failed for token=%s: %s", instrument_token, exc)
            return []

    def option_chain(self, exchange: str, underlying: str, expiry_date: str) -> dict[str, Any]:
        """Fetch live option chain + Greeks from Groww for F&O analytics."""
        ex_clean = exchange.strip().upper()
        _, groww_sym = _SYMBOL_TO_GROWW.get(
            (ex_clean, underlying.strip().upper()), ("CASH", underlying)
        )
        cache_key = (ex_clean, groww_sym, expiry_date)
        now_m = time.monotonic()
        hit = self._chain_cache.get(cache_key)
        if hit is not None and now_m - hit[0] < 3.0:
            return hit[1]
        self._limiter.wait()
        res = self._client.get(
            f"{_GROWW_BASE_URL}/option-chain/exchange/{ex_clean}/underlying/{groww_sym}",
            headers=self._headers(),
            params={"expiry_date": expiry_date},
        )
        res.raise_for_status()
        body = res.json()
        payload = body.get("payload") if isinstance(body.get("payload"), dict) else body
        self._chain_cache[cache_key] = (now_m, payload)
        return payload

    def option_contract_quote(
        self,
        exchange: str,
        underlying: str,
        expiry_date: str,
        strike: int,
        opt_type: str,
    ) -> dict[str, Any] | None:
        """Return live LTP & Greeks for a specific strike/CE|PE from Groww option chain."""
        try:
            chain = self.option_chain(exchange, underlying, expiry_date)
        except Exception as exc:
            log.warning(
                "Groww option chain fetch failed for %s:%s %s: %s",
                exchange,
                underlying,
                expiry_date,
                exc,
            )
            return None
        strikes = chain.get("strikes") if isinstance(chain, dict) else None
        if not isinstance(strikes, dict):
            return None
        row = strikes.get(str(strike)) or strikes.get(f"{strike}.0")
        if not isinstance(row, dict):
            return None
        leg = row.get(opt_type.upper())
        if not isinstance(leg, dict):
            return None
        ltp_val = leg.get("ltp") or leg.get("last_price")
        if ltp_val is None:
            return None
        greeks = leg.get("greeks") if isinstance(leg.get("greeks"), dict) else {}
        return {
            "ltp": float(ltp_val),
            "delta": greeks.get("delta"),
            "iv": greeks.get("iv"),
            "oi": leg.get("open_interest"),
            "trading_symbol": leg.get("trading_symbol"),
        }

    def can_stream(self) -> bool:
        return False

    def start_stream(
        self,
        subscriptions: dict[int, tuple[str, str]],
        on_quotes: QuoteCallback,
    ) -> None:
        return None

    def subscribe(self, subscriptions: dict[int, tuple[str, str]]) -> None:
        return None

    def unsubscribe(self, tokens: list[int]) -> None:
        return None

    def stop_stream(self) -> None:
        return None
