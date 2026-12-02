"""FastAPI process. Binds to 127.0.0.1:5000 so the Kite redirect URL stays put."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import unquote, urlparse

from ai.client import LLMClient, SafeLLMRouter, build_llm_client, summarize_market
from ai.facts import build_facts_document
from backtest.adjustments import CorporateActionRecord, adjust_bars
from backtest.engine import run_walk_forward
from backtest.scenarios import compute_scenarios
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from indicators.structure import analyze_structure
from indicators.ta import compute_indicators, compute_overlays
from ingest.candles import Bar, LiveCandleBuilder, TickEvent
from ingest.freshness import classify
from ingest.resample import resample
from market.breadth import (
    compute_breadth_and_movers,
    compute_sector_performance,
    external_unavailable_panels,
)
from market.holidays import load_calendar, sync_calendar_to_store
from market.session import IST, SessionState, evaluate_session
from market.universe import resolve
from news.feeds import load_news_config
from news.ingest import enrich_news_item, fetch_news_feeds
from news.intelligence import process_news_intelligence
from options.analytics import (
    bsm_greeks,
    compute_max_pain,
    compute_oi_change,
    compute_payoff_summary,
    compute_pcr,
    implied_volatility,
    load_options_config,
    merge_greek_provenance,
)
from outlook.explain import explain_market_outlook
from outlook.ledger import LedgerRequiresPostgresError, list_forecasts
from outlook.resolver import resolve_due_forecasts
from outlook.scorecard import load_scorecard
from outlook.service import evaluate_and_log_instrument, load_runtime_outlook_configs
from paper.blotter import (
    close_paper_trade,
    compute_paper_stats,
    compute_unrealized_pnl,
    open_paper_trade,
)
from paper.journal import compute_journal_analytics
from providers.base import InstrumentRecord, QuoteRecord, resolve_volatility_index_symbol
from providers.budget import RequestBudgetManager, RequestPriority
from providers.capabilities import resolve_provider_capability
from providers.caps import CapAllocation, SymbolRequest, enforce_symbol_cap
from providers.factory import build_provider
from providers.groww.provider import GrowwProvider
from providers.kite.provider import KiteProvider, next_6am_ist
from providers.poller import UniverseQuotePoller, load_breadth_universe
from pydantic import BaseModel
from reports.skeletons import (
    build_closing_skeleton,
    build_next_day_prep_skeleton,
    build_pre_market_skeleton,
)
from risk.costs import load_cost_schedule
from risk.lockout import evaluate_lockout
from risk.sizer import SizeRequest, size_position
from setups.engine import (
    INTRADAY_SETUPS,
    SWING_HORIZONS,
    SWING_SETUPS,
    RiskConfigData,
    evaluate_setup,
)
from setups.validation import load_setup_validation_report
from tips.verifier import (
    DISCLAIMER as TIPS_DISCLAIMER,
)
from tips.verifier import (
    HEADLINE_INDICES,
    HIGHER_TIMEFRAME_MAP,
    next_index_expiry,
    verify_tip_candidate,
)

from app.config import Settings
from app.crypto import decrypt_token, encrypt_token
from app.quotes import dashboard_rows, dec_str, persist_quotes
from app.scheduler import KNOWN_SCHEDULER_JOBS
from app.schema import ensure_outlook_restricted_role, migrate
from app.store import MemoryStore, PostgresStore

log = logging.getLogger("market")

INTERVALS = {
    "1m": "minute",
    "3m": "3minute",
    "5m": "5minute",
    "15m": "15minute",
    "30m": "30minute",
    "1h": "60minute",
    "1d": "day",
}
INTRADAY_RESAMPLE = {"3m", "5m", "15m", "30m", "1h", "4h"}
DAILY_RESAMPLE = {"1w", "1mo"}
VALID_TIMEFRAMES = {"1m", "3m", "5m", "15m", "30m", "1h", "4h", "1d", "1w", "1mo"}


class WatchlistIn(BaseModel):
    name: str


class WatchItemIn(BaseModel):
    exchange: str
    tradingsymbol: str


class SummaryRequest(BaseModel):
    exchange: str = "NSE"
    tradingsymbol: str = "NIFTY 50"
    timeframe: str = "1d"


class RiskConfigIn(BaseModel):
    capital: str
    risk_per_trade_pct: str
    risk_per_trade_inr: str | None = None
    max_daily_loss_inr: str
    max_trades_per_day: int
    max_open_positions: int
    min_reward_risk: str
    style: str = "intraday"
    preferred_mode: str = "both"
    loss_measure: str = "realized_only"


class SizeIn(BaseModel):
    entry: str
    stop: str
    target: str | None = None
    side: str = "long"
    style: str = "intraday"
    exchange: str = "NSE"
    lot_size: int = 1
    freshness: str = "LIVE"


class SetupEvalIn(BaseModel):
    exchange: str = "NSE"
    tradingsymbol: str = "NIFTY 50"
    style: str = "intraday"
    setup_type: str = "sr_breakout"
    holding_period: str | None = None
    timeframe: str = "5m"


class PaperOpenIn(BaseModel):
    exchange: str
    tradingsymbol: str
    setup_id: int | None = None
    style: str = "intraday"
    setup_type: str = "manual"
    direction: str = "long"
    quantity: int
    entry_price: str | None = None
    stop_loss: str
    target: str | None = None


class PaperCloseIn(BaseModel):
    exit_price: str | None = None


class JournalIn(BaseModel):
    paper_trade_id: int | None = None
    tradingsymbol: str | None = None
    strategy: str | None = None
    notes: str | None = None
    market_conditions: str | None = None
    emotional_notes: str | None = None


class BacktestRunIn(BaseModel):
    exchange: str = "NSE"
    tradingsymbol: str = "NIFTY 50"
    style: str = "swing"
    strategy: str = "trend_continuation"
    timeframe: str = "1d"
    min_sample_size: int = 30


class CorpActionIn(BaseModel):
    exchange: str
    tradingsymbol: str
    action_type: str
    ex_date: str
    ratio_numerator: str | None = None
    ratio_denominator: str | None = None
    cash_amount: str | None = None
    source: str = "manual"


class ChartDrawingIn(BaseModel):
    id: str
    exchange: str
    tradingsymbol: str
    timeframe: str
    kind: str  # trendline | horizontal | fibonacci | rectangle
    points: list[dict]
    label: str = ""
    color: str = "#60a5fa"


class PriceAlertRuleIn(BaseModel):
    exchange: str
    tradingsymbol: str
    condition: str  # above | below
    target_price: str


class OptionLegIn(BaseModel):
    option_type: str  # CE | PE
    side: str  # BUY | SELL
    strike: float
    premium: float
    quantity: int = 1


class OptionsAnalyzeIn(BaseModel):
    spot: float
    strike: float
    days_to_expiry: float
    option_type: str = "CE"
    volatility: float | None = 0.16
    market_price: float | None = None
    risk_free_rate: float | None = None
    dividend_yield: float | None = None
    provider_greeks: dict[str, float] | None = None
    provider_name: str | None = None
    lot_size: int = 1
    legs: list[OptionLegIn] | None = None


class OptionsChainSummaryIn(BaseModel):
    rows: list[dict] = []


class TipVerifyIn(BaseModel):
    exchange: str = "NSE"
    tradingsymbol: str = "NIFTY 50"
    timeframe: str = "5m"
    mode: str = "FNO"
    allow_simulated: bool = False
    allow_moderate_risk: bool = False


class TipScanIn(BaseModel):
    timeframe: str = "5m"
    mode: str = "FNO"
    allow_simulated: bool = False
    allow_moderate_risk: bool = False


class Hub:
    def __init__(self) -> None:
        self.clients: set[asyncio.Queue] = set()

    async def publish(self, message: dict) -> None:
        for queue in list(self.clients):
            if queue.full():
                continue
            queue.put_nowait(message)


def create_app(
    settings: Settings | None = None,
    store: MemoryStore | None = None,
    provider=None,
    llm_client: LLMClient | None = None,
    clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    settings = settings or Settings()
    now_fn: Callable[[], datetime] = clock or (lambda: datetime.now(IST))
    calendar = load_calendar(settings.holidays_path)
    news_config = load_news_config(settings.news_feeds_path)
    costs = load_cost_schedule(settings.costs_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.clock = now_fn
        app.state.calendar = calendar
        app.state.news_config = news_config
        app.state.costs = costs
        app.state.feed_errors = []
        app.state.hub = Hub()
        app.state.db_error = None
        app.state.redis_error = None
        app.state.live_quotes = {}
        app.state.candle_builder = LiveCandleBuilder()
        app.state.loop = asyncio.get_running_loop()
        app.state.redis = _redis(settings)
        if app.state.redis is None:
            app.state.redis_error = "unavailable"
        if store is None:
            app.state.store, app.state.db_error = _open_store(settings)
        else:
            app.state.store = store
        sync_calendar_to_store(calendar, app.state.store)
        app.state.store.ensure_daily_risk_state(_now(app).date())
        if provider is None:
            token, expiry = _saved_token(app.state.store, settings)
            prov_name = settings.data_provider
            app.state.provider = build_provider(
                settings,
                token,
                expiry,
                on_session_invalid=lambda: app.state.store.invalidate_session(prov_name),
            )
            if (
                isinstance(app.state.provider, GrowwProvider)
                and not app.state.provider.access_token
                and settings.groww_api_key
                and settings.groww_api_secret
            ):
                try:
                    g_tok, g_exp = app.state.provider.authenticate(_now(app))
                    if settings.app_secret:
                        blob = encrypt_token(settings.app_secret, g_tok)
                        app.state.store.save_session("groww", "groww", blob, _now(app), g_exp)
                except Exception as exc:
                    log.warning("Groww startup token generation failed: %s", exc)
                    app.state.provider.last_error = str(exc)
        else:
            app.state.provider = provider
        if llm_client is None:
            app.state.llm_client = _safe_llm_client(settings, store=app.state.store)
        else:
            app.state.llm_client = llm_client
        _init_provider_runtime(app)
        _bootstrap(app.state.store, app.state.provider)
        _start_provider_stream(app)
        task = asyncio.create_task(_poll(app))
        yield
        task.cancel()
        try:
            app.state.provider.stop_stream()
        except Exception:
            log.debug("Ignoring stream stop error during shutdown", exc_info=True)
        if store is None and hasattr(app.state.store, "close"):
            app.state.store.close()

    app = FastAPI(title="Market terminal", lifespan=lifespan)
    app.state.settings = settings
    app.state.clock = now_fn
    app.state.calendar = calendar
    app.state.news_config = news_config
    app.state.costs = costs
    app.state.feed_errors = []
    app.state.hub = Hub()
    app.state.db_error = None
    app.state.redis_error = "unavailable"
    app.state.redis = None
    app.state.live_quotes = {}
    app.state.candle_builder = LiveCandleBuilder()
    app.state.llm_client = llm_client
    app.state.breadth_universe = load_breadth_universe()
    app.state.cap_allocation = None
    if store is not None:
        app.state.store = store
    if provider is not None:
        app.state.provider = provider
    if store is not None and provider is not None:
        _init_provider_runtime(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/")
    def root():
        return {
            "service": "market-terminal",
            "status": "ok",
            "health": "/health",
            "docs": "/docs",
        }

    @app.get("/health")
    def health():
        db_up = app.state.db_error is None and app.state.store.kind == "postgres"
        database = "up" if db_up else "unavailable"
        if store is not None and store.kind == "memory":
            database = "memory"
        return {
            "status": "ok" if database == "up" and app.state.redis_error is None else "degraded",
            "database": database,
            "redis": "up" if app.state.redis_error is None else "unavailable",
            "provider": app.state.provider.name,
        }

    @app.get("/api/provider/status")
    def provider_status():
        current = app.state.provider.status()
        cap, budget = _ensure_provider_runtime(app)
        alloc: CapAllocation | None = getattr(app.state, "cap_allocation", None)
        s_state = getattr(current, "session_state", "NOT_CONFIGURED")
        return {
            "provider": current.provider,
            "connected": current.connected,
            "session_state": s_state,
            "message": current.message,
            "expires_at": current.expires_at.isoformat() if current.expires_at else None,
            "last_error": current.last_error,
            "login_path": (
                "/auth/kite/login"
                if current.provider == "kite" and s_state != "NOT_CONFIGURED"
                else (
                    "/auth/groww/refresh"
                    if current.provider == "groww" and s_state != "NOT_CONFIGURED"
                    else None
                )
            ),
            "capabilities": cap.to_dict(),
            "budget": budget.snapshot(),
            "subscription_caps": alloc.summary() if alloc is not None else None,
        }

    @app.get("/api/provider/budget")
    def provider_budget():
        cap, budget = _ensure_provider_runtime(app)
        alloc: CapAllocation | None = getattr(app.state, "cap_allocation", None)
        return {
            "budget": budget.snapshot(),
            "capabilities": {
                "provider_name": cap.provider_name,
                "max_live_symbols": cap.max_live_symbols,
                "batch_quote_size": cap.batch_quote_size,
                "single_instrument_quote_only": cap.single_instrument_quote_only,
                "stream_carries_volume": cap.stream_carries_volume,
                "supplies_option_greeks": cap.supplies_option_greeks,
                "supports_vix": cap.supports_vix,
            },
            "subscription_caps": alloc.summary() if alloc is not None else None,
        }

    @app.get("/api/session")
    def session():
        snap = evaluate_session(_now(app), app.state.calendar)
        return {
            "state": snap.state.value,
            "label": snap.label,
            "allows_live": snap.allows_live,
            "detail": snap.detail,
            "calendar": app.state.calendar.source,
        }

    @app.get("/api/quotes")
    def quotes():
        session_snap, cards, watch = dashboard_rows(
            app.state.store,
            app.state.provider,
            app.state.settings,
            app.state.calendar,
            live_cache=app.state.live_quotes, now=_now(app),
        )
        return {
            "session": {
                "state": session_snap.state.value,
                "label": session_snap.label,
                "allows_live": session_snap.allows_live,
                "detail": session_snap.detail,
                "calendar": app.state.calendar.source,
            },
            "indices": [row for row in cards if row["role"] == "headline"],
            "sectors": [row for row in cards if row["role"] == "sector"],
            "watchlist": watch,
        }

    @app.get("/api/instruments/search")
    def search(q: str = ""):
        rows = app.state.store.search(q)
        return [
            {
                "id": row.id,
                "exchange": row.exchange,
                "tradingsymbol": row.tradingsymbol,
                "name": row.name,
            }
            for row in rows
        ]

    @app.get("/api/watchlists")
    def watchlists():
        return [
            {
                "id": item.id,
                "name": item.name,
                "items": [
                    {
                        "instrument_id": entry.instrument_id,
                        "exchange": entry.exchange,
                        "tradingsymbol": entry.tradingsymbol,
                        "position": entry.position,
                    }
                    for entry in item.items
                ],
            }
            for item in app.state.store.list_watchlists()
        ]

    @app.post("/api/watchlists", status_code=201)
    def create_watchlist(body: WatchlistIn):
        watchlist = app.state.store.create_watchlist(body.name)
        return {"id": watchlist.id, "name": watchlist.name, "items": []}

    @app.delete("/api/watchlists/{watchlist_id}")
    def delete_watchlist(watchlist_id: int):
        app.state.store.delete_watchlist(watchlist_id)
        return {"ok": True}

    @app.post("/api/watchlists/{watchlist_id}/items")
    def add_item(watchlist_id: int, body: WatchItemIn):
        exchange = body.exchange.strip().upper()
        symbol = body.tradingsymbol.strip().upper()
        if (
            app.state.store.get(exchange, symbol) is None
            and app.state.provider.name == "simulated"
        ):
            _add_simulated_symbol(app.state.store, exchange, symbol)
        try:
            item = app.state.store.add_item(watchlist_id, exchange, symbol)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        row = app.state.store.get(exchange, symbol)
        if row is not None and row.instrument_token is not None:
            app.state.provider.subscribe({row.instrument_token: (exchange, symbol)})
        return {
            "instrument_id": item.instrument_id,
            "exchange": item.exchange,
            "tradingsymbol": item.tradingsymbol,
        }

    @app.delete("/api/watchlists/{watchlist_id}/items/{instrument_id}")
    def remove_item(watchlist_id: int, instrument_id: int):
        app.state.store.remove_item(watchlist_id, instrument_id)
        return {"ok": True}

    @app.get("/api/candles")
    def candles(
        exchange: str = "",
        tradingsymbol: str = "",
        instrument: str = "",
        timeframe: str = "5m",
        from_ts: str | None = Query(default=None, alias="from"),
        to_ts: str | None = Query(default=None, alias="to"),
    ):
        if timeframe not in VALID_TIMEFRAMES:
            raise HTTPException(
                status_code=400,
                detail="timeframe must be 1m, 3m, 5m, 15m, 30m, 1h, 4h, 1d, 1w, or 1mo",
            )
        ex_clean, sym_clean = _split_instrument(exchange, tradingsymbol, instrument)
        row = app.state.store.get(ex_clean, sym_clean)
        if row is None or row.instrument_token is None:
            raise HTTPException(status_code=404, detail="instrument is not in the dump")

        end = _parse_ts(to_ts) or _now(app)
        start = _parse_ts(from_ts) or _default_start(end, timeframe)
        cached = _load_or_build_candles(
            app.state.store,
            app.state.provider,
            row.id,
            row.instrument_token,
            timeframe,
            start,
            end,
        )
        return {
            "exchange": ex_clean,
            "tradingsymbol": sym_clean,
            "timeframe": timeframe,
            "candles": [
                {
                    "time": int(bar.open_time.timestamp()),
                    "open": dec_str(bar.open),
                    "high": dec_str(bar.high),
                    "low": dec_str(bar.low),
                    "close": dec_str(bar.close),
                    "volume": dec_str(bar.volume),
                    "is_gap": bar.is_gap,
                    "has_gap": bar.has_gap,
                    "source": bar.source,
                }
                for bar in cached
                if not bar.is_gap
            ],
        }

    @app.get("/api/analysis")
    def analysis(
        exchange: str = "NSE",
        tradingsymbol: str = "NIFTY 50",
        timeframe: str = "1d",
    ):
        if timeframe not in VALID_TIMEFRAMES:
            raise HTTPException(status_code=400, detail="Unsupported timeframe")
        ex_clean = exchange.strip().upper()
        sym_clean = tradingsymbol.strip().upper()
        return _compute_analysis_payload(app, ex_clean, sym_clean, timeframe)

    @app.get("/api/market/overview")
    def market_overview():
        session_snap, cards, watch = dashboard_rows(
            app.state.store,
            app.state.provider,
            app.state.settings,
            app.state.calendar,
            live_cache=app.state.live_quotes, now=_now(app),
        )
        session_dict = {
            "state": session_snap.state.value,
            "label": session_snap.label,
            "allows_live": session_snap.allows_live,
            "calendar": app.state.calendar.source,
        }
        indices = [row for row in cards if row["role"] == "headline"]
        sectors_ranked = compute_sector_performance(
            [row for row in cards if row["role"] == "sector"]
        )
        breadth = compute_breadth_and_movers(
            watch,
            universe_name=app.state.breadth_universe.universe_name,
            refreshed_at=app.state.poller.last_refreshed_at
            if hasattr(app.state, "poller")
            else None,
            now=_now(app),
        )
        news_rows = _enriched_news(app)
        now = _now(app)
        today = now.date()

        def _report_or_skeleton(kind: str, builder) -> dict:
            saved = app.state.store.load_market_report(kind=kind, report_date=today)
            if saved is not None and isinstance(saved.get("payload"), dict):
                return {**saved["payload"], "persisted": True}
            return {**builder(), "persisted": False}

        return {
            "session": session_dict,
            "sector_performance": sectors_ranked,
            "breadth": breadth,
            "external": external_unavailable_panels(),
            "reports": {
                "pre_market": _report_or_skeleton(
                    "pre_market",
                    lambda: build_pre_market_skeleton(
                        session=session_dict,
                        indices=indices,
                        sectors=sectors_ranked,
                        breadth=breadth,
                        news_items=news_rows,
                        as_of=now,
                    ),
                ),
                "closing": _report_or_skeleton(
                    "closing",
                    lambda: build_closing_skeleton(
                        session=session_dict,
                        indices=indices,
                        sectors=sectors_ranked,
                        breadth=breadth,
                        news_items=news_rows,
                        as_of=now,
                    ),
                ),
                "next_day_prep": _report_or_skeleton(
                    "next_day_prep",
                    lambda: build_next_day_prep_skeleton(
                        session=session_dict,
                        indices=indices,
                        sectors=sectors_ranked,
                        breadth=breadth,
                        news_items=news_rows,
                        as_of=now,
                    ),
                ),
            },
        }

    @app.get("/api/news")
    def get_news(limit: int = 30):
        enriched = _enriched_news(app, limit=limit, allow_llm=False)
        return {
            **_split_news_buckets(enriched),
            "llm_status": _llm_status_label(app.state.llm_client),
            "feed_errors": app.state.feed_errors,
            "stale_after_hours": app.state.settings.news_stale_hours,
        }

    @app.post("/api/news/refresh")
    def refresh_news():
        records, errors = fetch_news_feeds(app.state.news_config.feeds)
        inserted = app.state.store.save_news_items(records)
        app.state.feed_errors = errors
        enriched = _enriched_news(app, allow_llm=True)
        return {
            "inserted": inserted,
            "total_fetched": len(records),
            "feed_errors": errors,
            "llm_status": _llm_status_label(app.state.llm_client),
            **_split_news_buckets(enriched),
        }

    @app.get("/api/ai/facts")
    def ai_facts(
        exchange: str = "NSE",
        tradingsymbol: str = "NIFTY 50",
        timeframe: str = "1d",
    ):
        return _build_ai_facts(
            app, exchange.strip().upper(), tradingsymbol.strip().upper(), timeframe
        )

    @app.post("/api/ai/summary")
    def ai_summary(body: SummaryRequest):
        ex_clean = body.exchange.strip().upper()
        sym_clean = body.tradingsymbol.strip().upper()
        tf = body.timeframe if body.timeframe in VALID_TIMEFRAMES else "1d"
        facts = _build_ai_facts(app, ex_clean, sym_clean, tf)
        result = summarize_market(app.state.llm_client, facts, store=app.state.store)
        return {
            **result,
            "llm_status": _llm_status_label(app.state.llm_client),
            "facts": facts,
        }

    @app.get("/api/risk/config")
    def get_risk_config():
        cfg = app.state.store.load_risk_config()
        costs = app.state.costs
        return {
            "capital": str(cfg.capital),
            "risk_per_trade_pct": str(cfg.risk_per_trade_pct),
            "risk_per_trade_inr": str(cfg.risk_per_trade_inr) if cfg.risk_per_trade_inr else None,
            "max_daily_loss_inr": str(cfg.max_daily_loss_inr),
            "max_trades_per_day": cfg.max_trades_per_day,
            "max_open_positions": cfg.max_open_positions,
            "min_reward_risk": str(cfg.min_reward_risk),
            "style": cfg.style,
            "preferred_mode": cfg.preferred_mode,
            "loss_measure": cfg.loss_measure,
            "costs_verified_on": costs.verified_on.isoformat() if costs.verified_on else None,
            "costs_source_url": costs.source_url,
            "costs_valid": costs.is_verified(_now(app).date()),
        }

    @app.put("/api/risk/config")
    def update_risk_config(body: RiskConfigIn):
        cfg = RiskConfigData(
            capital=Decimal(body.capital),
            risk_per_trade_pct=Decimal(body.risk_per_trade_pct),
            risk_per_trade_inr=(
                Decimal(body.risk_per_trade_inr) if body.risk_per_trade_inr else None
            ),
            max_daily_loss_inr=Decimal(body.max_daily_loss_inr),
            max_trades_per_day=body.max_trades_per_day,
            max_open_positions=body.max_open_positions,
            min_reward_risk=Decimal(body.min_reward_risk),
            style=body.style,
            preferred_mode=body.preferred_mode,
            loss_measure=body.loss_measure,
        )
        app.state.store.save_risk_config(cfg, costs_verified_on=app.state.costs.verified_on)
        return get_risk_config()

    @app.get("/api/risk/state")
    def get_risk_state():
        today = _now(app).date()
        cfg = app.state.store.load_risk_config()
        state = app.state.store.load_daily_risk_state(today)
        lock = evaluate_lockout(
            state,
            today=today,
            max_daily_loss_inr=cfg.max_daily_loss_inr,
            max_trades_per_day=cfg.max_trades_per_day,
        )
        return {
            "session_date": today.isoformat(),
            "realized_loss_inr": str(state.realized_loss_inr),
            "max_daily_loss_inr": str(cfg.max_daily_loss_inr),
            "closed_trades_count": state.closed_trades_count,
            "max_trades_per_day": cfg.max_trades_per_day,
            "state": lock.state,
            "can_trade": lock.can_trade,
            "reason": lock.reason,
        }

    @app.post("/api/risk/size")
    def compute_size(body: SizeIn):
        cfg = app.state.store.load_risk_config()
        res = size_position(
            SizeRequest(
                entry=Decimal(body.entry),
                stop=Decimal(body.stop),
                side=body.side,
                capital=cfg.capital,
                risk_pct=cfg.risk_per_trade_pct / Decimal("100"),
                risk_inr_cap=cfg.risk_per_trade_inr,
                lot_size=body.lot_size,
                costs=app.state.costs,
                freshness=body.freshness,
                target=Decimal(body.target) if body.target else None,
                min_reward_risk=cfg.min_reward_risk,
                style=body.style,
                exchange=body.exchange,
                as_of_date=_now(app).date(),
            )
        )
        return {
            "quantity": res.quantity,
            "risk_per_unit": str(res.risk_per_unit),
            "max_risk_amount": str(res.max_risk_amount),
            "estimated_costs_per_unit": str(res.estimated_costs_per_unit),
            "max_loss_inr": str(res.max_loss_inr),
            "reward_risk": str(res.reward_risk) if res.reward_risk is not None else None,
            "rejected_reason": res.rejected_reason,
        }

    @app.get("/api/setups")
    def list_setups():
        return {
            "intraday_types": list(INTRADAY_SETUPS),
            "swing_types": list(SWING_SETUPS),
            "swing_horizons": list(SWING_HORIZONS),
            "validation": load_setup_validation_report(),
            "setups": app.state.store.list_trade_setups(),
        }

    @app.get("/api/setups/validation")
    def setups_validation():
        rep = load_setup_validation_report()
        if rep is None:
            return {"status": "UNAVAILABLE", "swing_rules": [], "intraday_rules": []}
        return {"status": "OK", **rep}

    @app.post("/api/setups/evaluate")
    def evaluate_trade_setup(body: SetupEvalIn):
        ex_clean = body.exchange.strip().upper()
        sym_clean = body.tradingsymbol.strip().upper()
        row = app.state.store.get(ex_clean, sym_clean)
        if row is None or row.instrument_token is None:
            raise HTTPException(status_code=404, detail="Instrument not in dump")

        now = _now(app)
        session_snap = evaluate_session(now, app.state.calendar)
        bars = _load_or_build_candles(
            app.state.store,
            app.state.provider,
            row.id,
            row.instrument_token,
            body.timeframe,
            _default_start(now, body.timeframe),
            now,
        )
        quote = app.state.live_quotes.get((ex_clean, sym_clean)) or app.state.store.load_quotes(
            [(ex_clean, sym_clean)]
        ).get((ex_clean, sym_clean))
        kind = "index" if any(
            item.exchange == ex_clean and item.tradingsymbol == sym_clean
            for item in resolve(app.state.store.symbol_map())
        ) else "equity"
        freshness = (
            classify(
                now,
                quote.exchange_timestamp if quote else None,
                session=session_snap,
                kind=kind,
                provider_connected=app.state.provider.status().connected,
                source=quote.source if quote else "unknown",
                stale_index_seconds=app.state.settings.stale_index_seconds,
                stale_equity_seconds=app.state.settings.stale_equity_seconds,
                unavailable_seconds=app.state.settings.unavailable_seconds,
            )
            if quote
            else "UNAVAILABLE"
        )
        cfg = app.state.store.load_risk_config()
        state = app.state.store.load_daily_risk_state(now.date())
        open_count = sum(
            1 for t in app.state.store.list_paper_trades() if t.status == "open"
        )
        matching_runs = [
            r
            for r in app.state.store.list_backtest_runs()
            if r["strategy"] == body.setup_type and r["tradingsymbol"] == sym_clean
        ]
        sample_size = matching_runs[0]["sample_size"] if matching_runs else None

        ev = evaluate_setup(
            exchange=ex_clean,
            tradingsymbol=sym_clean,
            bars=bars,
            style=body.style,
            setup_type=body.setup_type,
            holding_period=body.holding_period,
            lot_size=1,
            freshness=freshness,
            session_state=session_snap.state.value,
            risk_config=cfg,
            daily_risk_state=state,
            open_positions_count=open_count,
            costs=app.state.costs,
            now=now,
            backtest_sample_size=sample_size,
        )
        sid = app.state.store.save_trade_setup(ev, row.id)
        if ev.status == "actionable":
            app.state.store.create_in_app_alert(
                category="setup_triggered",
                severity="info",
                exchange=ex_clean,
                tradingsymbol=sym_clean,
                title=f"Setup triggered: {sym_clean} {ev.setup_type}",
                message=(
                    f"{(ev.direction or '').upper()} Entry {ev.entry_low}–{ev.entry_high}, "
                    f"Stop {ev.stop_loss}, T1 {ev.target_1}"
                ),
                dedupe_key=f"setup:{sid}",
                now=now,
            )
        elif ev.status == "locked_daily_loss":
            app.state.store.create_in_app_alert(
                category="risk_lockout",
                severity="critical",
                exchange=ex_clean,
                tradingsymbol=sym_clean,
                title="Daily risk lockout active",
                message=ev.no_trade_reason or "Risk lockout triggered",
                dedupe_key=f"lockout:{now.date().isoformat()}:LOCKED_DAILY_LOSS",
                now=now,
            )
        return app.state.store.list_trade_setups(1)[0] | {"id": sid}

    @app.get("/api/paper/trades")
    def get_paper_trades():
        trades = app.state.store.list_paper_trades()
        quotes_map = app.state.store.load_quotes()
        quotes_map.update(app.state.live_quotes)
        out = []
        for t in trades:
            cur_q = quotes_map.get((t.exchange, t.tradingsymbol))
            unr = compute_unrealized_pnl(t, cur_q.last_price if cur_q else None)
            out.append(
                {
                    "id": t.id,
                    "setup_id": t.setup_id,
                    "exchange": t.exchange,
                    "tradingsymbol": t.tradingsymbol,
                    "style": t.style,
                    "setup_type": t.setup_type,
                    "status": t.status,
                    "direction": t.direction,
                    "quantity": t.quantity,
                    "entry_price": str(t.entry_price),
                    "exit_price": str(t.exit_price) if t.exit_price is not None else None,
                    "stop_loss": str(t.stop_loss),
                    "target": str(t.target) if t.target is not None else None,
                    "opened_at": t.opened_at.isoformat(),
                    "closed_at": t.closed_at.isoformat() if t.closed_at else None,
                    "pnl_inr": str(t.pnl_inr) if t.pnl_inr is not None else None,
                    "unrealized_pnl_inr": str(unr) if unr is not None else None,
                    "charges_inr": str(t.charges_inr) if t.charges_inr is not None else None,
                    "price_source": t.price_source,
                }
            )
        return {
            "trades": out,
            "stats": compute_paper_stats(trades),
        }

    @app.post("/api/paper/trades")
    def create_paper_trade(body: PaperOpenIn):
        ex_clean = body.exchange.strip().upper()
        sym_clean = body.tradingsymbol.strip().upper()
        row = app.state.store.get(ex_clean, sym_clean)
        if row is None:
            raise HTTPException(status_code=404, detail="Instrument not in dump")
        now = _now(app)
        session_snap = evaluate_session(now, app.state.calendar)
        quote = app.state.live_quotes.get((ex_clean, sym_clean)) or app.state.store.load_quotes(
            [(ex_clean, sym_clean)]
        ).get((ex_clean, sym_clean))
        if quote is None or quote.last_price is None:
            raise HTTPException(status_code=400, detail="No live market price available")

        freshness = classify(
            now,
            quote.exchange_timestamp,
            session=session_snap,
            kind="equity",
            provider_connected=app.state.provider.status().connected,
            source=quote.source,
            stale_index_seconds=app.state.settings.stale_index_seconds,
            stale_equity_seconds=app.state.settings.stale_equity_seconds,
            unavailable_seconds=app.state.settings.unavailable_seconds,
        )
        cfg = app.state.store.load_risk_config()
        state = app.state.store.load_daily_risk_state(now.date())
        open_count = sum(
            1 for t in app.state.store.list_paper_trades() if t.status == "open"
        )
        entry_px = Decimal(body.entry_price) if body.entry_price else quote.last_price
        try:
            trade = open_paper_trade(
                trade_id=app.state.store.next_paper_trade_id(),
                setup_id=body.setup_id,
                instrument_id=row.id,
                exchange=ex_clean,
                tradingsymbol=sym_clean,
                style=body.style,
                setup_type=body.setup_type,
                direction=body.direction,
                quantity=body.quantity,
                entry_price=entry_px,
                stop_loss=Decimal(body.stop_loss),
                target=Decimal(body.target) if body.target else None,
                price_source=quote.source,
                freshness=freshness,
                risk_config=cfg,
                daily_risk_state=state,
                open_positions_count=open_count,
                now=now,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        saved = app.state.store.save_paper_trade(trade)
        return {"id": saved.id, "status": saved.status, "price_source": saved.price_source}

    @app.post("/api/paper/trades/{trade_id}/close")
    def close_paper_trade_route(trade_id: int, body: PaperCloseIn):
        trade = app.state.store.get_paper_trade(trade_id)
        if trade is None:
            raise HTTPException(status_code=404, detail="Paper trade not found")
        quote = app.state.live_quotes.get(
            (trade.exchange, trade.tradingsymbol)
        ) or app.state.store.load_quotes([(trade.exchange, trade.tradingsymbol)]).get(
            (trade.exchange, trade.tradingsymbol)
        )
        exit_px = (
            Decimal(body.exit_price)
            if body.exit_price
            else (quote.last_price if quote else None)
        )
        if exit_px is None:
            raise HTTPException(status_code=400, detail="No exit price or live quote available")
        now = _now(app)
        cfg = app.state.store.load_risk_config()
        state = app.state.store.load_daily_risk_state(now.date())
        try:
            closed, next_state = close_paper_trade(
                trade,
                exit_price=exit_px,
                costs=app.state.costs,
                risk_config=cfg,
                daily_risk_state=state,
                now=now,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        app.state.store.save_paper_trade(closed)
        app.state.store.save_daily_risk_state(next_state)
        return {
            "id": closed.id,
            "status": closed.status,
            "pnl_inr": str(closed.pnl_inr),
            "charges_inr": str(closed.charges_inr),
            "risk_state": next_state.state,
        }

    @app.get("/api/journal")
    def list_journal():
        entries = app.state.store.list_journal_entries()
        trades = app.state.store.list_paper_trades()
        cfg = app.state.store.load_risk_config()
        return {
            "entries": [
                {
                    "id": e.id,
                    "paper_trade_id": e.paper_trade_id,
                    "session_date": e.session_date.isoformat(),
                    "tradingsymbol": e.tradingsymbol,
                    "strategy": e.strategy,
                    "notes": e.notes,
                    "market_conditions": e.market_conditions,
                    "emotional_notes": e.emotional_notes,
                    "created_at": e.created_at.isoformat(),
                }
                for e in entries
            ],
            "analytics": compute_journal_analytics(trades, entries, cfg),
        }

    @app.post("/api/journal")
    def create_journal(body: JournalIn):
        rec = app.state.store.add_journal_entry(
            paper_trade_id=body.paper_trade_id,
            session_date=_now(app).date(),
            instrument_id=None,
            tradingsymbol=body.tradingsymbol,
            strategy=body.strategy,
            notes=body.notes,
            market_conditions=body.market_conditions,
            emotional_notes=body.emotional_notes,
        )
        return {"id": rec.id, "session_date": rec.session_date.isoformat()}

    @app.get("/api/backtests")
    def get_backtests():
        return {"runs": app.state.store.list_backtest_runs()}

    @app.post("/api/backtests/run")
    def run_backtest_route(body: BacktestRunIn):
        ex_clean = body.exchange.strip().upper()
        sym_clean = body.tradingsymbol.strip().upper()
        row = app.state.store.get(ex_clean, sym_clean)
        if row is None or row.instrument_token is None:
            raise HTTPException(status_code=404, detail="Instrument not in dump")
        now = _now(app)
        bars = _load_or_build_candles(
            app.state.store,
            app.state.provider,
            row.id,
            row.instrument_token,
            body.timeframe,
            _default_start(now, body.timeframe),
            now,
        )
        actions = app.state.store.list_corporate_actions(row.id)
        adj_bars, basis = adjust_bars(bars, actions)
        cfg = app.state.store.load_risk_config()
        wf = run_walk_forward(
            bars=adj_bars,
            strategy=body.strategy,
            style=body.style,
            exchange=ex_clean,
            tradingsymbol=sym_clean,
            risk_config=cfg,
            costs=app.state.costs,
            min_sample_size=body.min_sample_size,
            adjustment_basis=basis,
            as_of_date=now.astimezone(IST).date(),
        )
        in_id = app.state.store.save_backtest_run(wf["in_sample"])
        out_id = app.state.store.save_backtest_run(wf["out_of_sample"])
        runs = app.state.store.list_backtest_runs(2)
        return {"in_sample_id": in_id, "out_of_sample_id": out_id, "runs": runs}

    @app.get("/api/scenarios")
    def get_scenarios(
        exchange: str = "NSE",
        tradingsymbol: str = "NIFTY 50",
        timeframe: str = "1d",
        horizon_bars: int = 5,
        min_sample_size: int = 30,
    ):
        ex_clean = exchange.strip().upper()
        sym_clean = tradingsymbol.strip().upper()
        row = app.state.store.get(ex_clean, sym_clean)
        if row is None or row.instrument_token is None:
            raise HTTPException(status_code=404, detail="Instrument not in dump")
        now = _now(app)
        bars = _load_or_build_candles(
            app.state.store,
            app.state.provider,
            row.id,
            row.instrument_token,
            timeframe,
            _default_start(now, timeframe),
            now,
        )
        return compute_scenarios(
            bars=bars,
            exchange=ex_clean,
            tradingsymbol=sym_clean,
            horizon_bars=horizon_bars,
            min_sample_size=min_sample_size,
        )

    @app.get("/api/corporate-actions")
    def list_corporate_actions_route(exchange: str = "NSE", tradingsymbol: str = "NIFTY 50"):
        ex_clean = exchange.strip().upper()
        sym_clean = tradingsymbol.strip().upper()
        row = app.state.store.get(ex_clean, sym_clean)
        if row is None:
            raise HTTPException(status_code=404, detail="Instrument not in dump")
        actions = app.state.store.list_corporate_actions(row.id)
        return {
            "actions": [
                {
                    "exchange": ex_clean,
                    "tradingsymbol": sym_clean,
                    "action_type": a.action_type,
                    "ex_date": a.ex_date.isoformat(),
                    "ratio_numerator": (
                        str(a.ratio_numerator) if a.ratio_numerator is not None else None
                    ),
                    "ratio_denominator": (
                        str(a.ratio_denominator) if a.ratio_denominator is not None else None
                    ),
                    "cash_amount": str(a.cash_amount) if a.cash_amount is not None else None,
                    "source": a.source,
                }
                for a in actions
            ]
        }

    @app.post("/api/corporate-actions")
    def add_corporate_action(body: CorpActionIn):
        from datetime import date as date_cls

        ex_clean = body.exchange.strip().upper()
        sym_clean = body.tradingsymbol.strip().upper()
        row = app.state.store.get(ex_clean, sym_clean)
        if row is None:
            raise HTTPException(status_code=404, detail="Instrument not in dump")
        action = CorporateActionRecord(
            instrument_id=row.id,
            action_type=body.action_type,
            ex_date=date_cls.fromisoformat(body.ex_date),
            ratio_numerator=Decimal(body.ratio_numerator) if body.ratio_numerator else None,
            ratio_denominator=Decimal(body.ratio_denominator) if body.ratio_denominator else None,
            cash_amount=Decimal(body.cash_amount) if body.cash_amount else None,
            source=body.source,
        )
        app.state.store.save_corporate_action(action)
        return {"ok": True}

    def _run_outlook_eval(
        exchange: str,
        tradingsymbol: str,
        horizon: str,
        *,
        persist: bool,
    ) -> dict:
        if horizon not in {"pre_market", "intraday", "next_session"}:
            raise HTTPException(
                status_code=400,
                detail="horizon must be pre_market, intraday, or next_session",
            )
        ex_clean = exchange.strip().upper()
        sym_clean = tradingsymbol.strip().upper()
        row = app.state.store.get(ex_clean, sym_clean)
        now = _now(app)
        session_snap = evaluate_session(now, app.state.calendar)
        tf = "15m" if horizon == "intraday" else "1d"
        bars: list[Bar] = []
        if row is not None and row.instrument_token is not None:
            bars = _load_or_build_candles(
                app.state.store,
                app.state.provider,
                row.id,
                row.instrument_token,
                tf,
                _default_start(now, tf),
                now,
            )

        def _load_ref(ref_ex: str, ref_sym: str, ref_tf: str | None = None) -> list[Bar] | None:
            r = app.state.store.get(ref_ex, ref_sym)
            if r is None or r.instrument_token is None:
                return None
            bar_tf = ref_tf or tf
            return _load_or_build_candles(
                app.state.store,
                app.state.provider,
                r.id,
                r.instrument_token,
                bar_tf,
                _default_start(now, bar_tf),
                now,
            )

        nifty_bars = _load_ref("NSE", "NIFTY 50") if sym_clean != "NIFTY 50" else None
        bank_bars = _load_ref("NSE", "NIFTY BANK") if sym_clean != "NIFTY BANK" else None
        latest_quote = app.state.live_quotes.get((ex_clean, sym_clean))
        if latest_quote is None:
            latest_quote = app.state.store.load_quotes([(ex_clean, sym_clean)]).get(
                (ex_clean, sym_clean)
            )
        source = latest_quote.source if latest_quote else (bars[-1].source if bars else None)
        quote_ts = (
            latest_quote.exchange_timestamp
            if latest_quote
            else (bars[-1].open_time if bars else None)
        )
        freshness = (
            classify(
                now,
                quote_ts,
                session=session_snap,
                kind="index",
                provider_connected=app.state.provider.status().connected,
                source=source or "unknown",
                stale_index_seconds=app.state.settings.stale_index_seconds,
                stale_equity_seconds=app.state.settings.stale_equity_seconds,
                unavailable_seconds=app.state.settings.unavailable_seconds,
            )
            if bars or latest_quote
            else "UNAVAILABLE"
        )
        vix_key = resolve_volatility_index_symbol(app.state.provider)
        vix_q = app.state.live_quotes.get(vix_key) if vix_key is not None else None
        if vix_q is None and vix_key is not None:
            vix_q = app.state.store.load_quotes([vix_key]).get(vix_key)
        vix_freshness = (
            classify(
                now,
                vix_q.exchange_timestamp,
                session=session_snap,
                kind="index",
                provider_connected=app.state.provider.status().connected,
                source=vix_q.source,
                stale_index_seconds=app.state.settings.stale_index_seconds,
                stale_equity_seconds=app.state.settings.stale_equity_seconds,
                unavailable_seconds=app.state.settings.unavailable_seconds,
            )
            if vix_q is not None and vix_q.last_price is not None and float(vix_q.last_price) > 0
            else "UNAVAILABLE"
        )
        vix_val = (
            float(vix_q.last_price)
            if vix_freshness == "LIVE" and vix_q is not None and vix_q.last_price is not None
            else None
        )
        vix_bars = (
            _load_ref(vix_key[0], vix_key[1], "1d")
            if (vix_key is not None and vix_freshness == "LIVE")
            else None
        )
        vix_by_date = (
            {
                b.open_time.astimezone(IST).date(): float(b.close)
                for b in vix_bars
                if b.close is not None and float(b.close) > 0
            }
            if vix_bars
            else None
        )
        outlook_cfg, events_cal = load_runtime_outlook_configs()
        return evaluate_and_log_instrument(
            store=app.state.store,
            exchange=ex_clean,
            tradingsymbol=sym_clean,
            horizon=horizon,
            now=now,
            bars=bars,
            nifty_bars=nifty_bars,
            bank_bars=bank_bars,
            data_freshness=freshness,
            outlook_config=outlook_cfg,
            events_calendar=events_cal,
            session_calendar=app.state.calendar,
            quote_india_vix=vix_val,
            india_vix_freshness=vix_freshness,
            india_vix_by_date=vix_by_date,
            stale_after_hours=app.state.settings.news_stale_hours,
            persist=persist,
        )

    @app.get("/api/outlook/latest")
    def get_outlook_latest(
        exchange: str = "NSE",
        tradingsymbol: str = "NIFTY 50",
        horizon: str = "next_session",
    ):
        """Main UI endpoint: context-only while NO_PROVEN_EDGE (no probabilities returned)."""
        res = _run_outlook_eval(exchange, tradingsymbol, horizon, persist=False)
        return res["context"]

    @app.post("/api/outlook/refresh")
    def refresh_outlook(
        exchange: str = "NSE",
        tradingsymbol: str = "NIFTY 50",
        horizon: str = "next_session",
    ):
        """Run shadow model + baselines and log to Postgres append-only ledger (no MemoryStore)."""
        res = _run_outlook_eval(exchange, tradingsymbol, horizon, persist=True)
        return res["context"]

    @app.get("/api/outlook/diagnostics")
    def get_outlook_diagnostics(
        exchange: str = "NSE",
        tradingsymbol: str = "NIFTY 50",
        horizon: str = "next_session",
        limit: int = 30,
    ):
        """Diagnostics view ONLY: returns shadow probabilities, baselines, and Postgres ledger."""
        res = _run_outlook_eval(exchange, tradingsymbol, horizon, persist=False)
        diag = res["diagnostics"]
        recent_rows: list[dict] = []
        try:
            records = list_forecasts(
                app.state.store,
                exchange=exchange,
                tradingsymbol=tradingsymbol,
                horizon=horizon,
                limit=limit,
            )
            recent_rows = [
                {
                    "id": rec.id,
                    "forecast_group_id": rec.forecast_group_id,
                    "created_at_utc": rec.created_at_utc.isoformat(),
                    "forecast_type": rec.forecast_type,
                    "model_name": rec.model_name,
                    "model_role": rec.model_role,
                    "prob_up": rec.prob_up,
                    "prob_flat": rec.prob_flat,
                    "prob_down": rec.prob_down,
                    "vol_pred_abs_pct": rec.vol_pred_abs_pct,
                    "vol_pred_hl_pct": rec.vol_pred_hl_pct,
                    "bias_label": rec.bias_label,
                    "no_call_reason": rec.no_call_reason,
                    "is_simulated": rec.is_simulated,
                }
                for rec in records
            ]
        except LedgerRequiresPostgresError:
            recent_rows = []
        diag["recent_ledger_rows"] = recent_rows
        return diag

    @app.get("/api/outlook/scorecard")
    def get_outlook_scorecard(
        exchange: str | None = None,
        tradingsymbol: str | None = None,
        horizon: str | None = None,
        include_simulated: bool = False,
    ):
        outlook_cfg, _ = load_runtime_outlook_configs()
        try:
            sc = load_scorecard(
                app.state.store,
                exchange=exchange,
                tradingsymbol=tradingsymbol,
                horizon=horizon,
                min_edge_n=outlook_cfg.scorecard.min_edge_n,
                bootstrap_resamples=outlook_cfg.scorecard.edge_bootstrap_resamples,
                include_simulated=include_simulated,
            )
            return {"status": "POSTGRES_ACTIVE", "scorecard": asdict(sc)}
        except LedgerRequiresPostgresError as exc:
            return {
                "status": "UNAVAILABLE_REQUIRES_POSTGRES",
                "reason": str(exc),
                "scorecard": None,
            }

    @app.post("/api/outlook/resolve")
    def resolve_outlook_now():
        outlook_cfg, _ = load_runtime_outlook_configs()
        try:
            summary = resolve_due_forecasts(
                app.state.store,
                now=_now(app),
                flat_atr_multiple=outlook_cfg.flat_atr_multiple,
            )
            return {"status": "POSTGRES_ACTIVE", **summary}
        except LedgerRequiresPostgresError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/outlook/explain")
    def explain_outlook_route(
        exchange: str = "NSE",
        tradingsymbol: str = "NIFTY 50",
        horizon: str = "next_session",
    ):
        res = _run_outlook_eval(exchange, tradingsymbol, horizon, persist=False)
        router = app.state.llm_client if isinstance(app.state.llm_client, SafeLLMRouter) else None
        explanation = explain_market_outlook(res["context"], router=router)
        return {
            **explanation,
            "llm_status": _llm_status_label(app.state.llm_client),
        }

    @app.get("/api/diagnostics/llm")
    def llm_diagnostics(limit: int = 30):
        client = app.state.llm_client
        is_router = isinstance(client, SafeLLMRouter)
        configured = is_router and client.is_configured if is_router else (client is not None)
        providers = client.configured_providers if is_router else (
            [{"name": client.provider, "model": client.model}] if client is not None else []
        )
        usage_rows = app.state.store.load_all_llm_usage(usage_date=_now(app).date())
        all_usage = app.state.store.load_all_llm_usage()
        audit_logs = app.state.store.list_llm_audit_logs(limit=limit)
        return {
            "llm_configured": configured,
            "status_label": _llm_status_label(client),
            "configured_providers": providers,
            "today_usage": usage_rows,
            "all_usage": all_usage,
            "recent_audit_logs": audit_logs,
        }

    @app.get("/api/diagnostics/jobs")
    def scheduler_jobs_diagnostics(limit: int = 40):
        now = _now(app)
        session_snap = evaluate_session(now, app.state.calendar)
        runs = app.state.store.list_scheduler_job_runs(limit=limit)
        latest_by_job: dict[str, dict] = {}
        for row in runs:
            jname = str(row.get("job_name") or "")
            if jname and jname not in latest_by_job:
                latest_by_job[jname] = row

        job_statuses = []
        for job_name in KNOWN_SCHEDULER_JOBS:
            latest = latest_by_job.get(job_name)
            job_statuses.append(
                {
                    "job_name": job_name,
                    "status": latest["status"] if latest else "PENDING",
                    "run_key": latest["run_key"] if latest else None,
                    "session_state": latest["session_state"] if latest else None,
                    "finished_at": latest["finished_at"] if latest else None,
                    "error_message": latest.get("error_message") if latest else None,
                    "summary_json": latest.get("summary_json") if latest else {},
                }
            )
        return {
            "timestamp_ist": now.isoformat(),
            "session_state": session_snap.state.value,
            "session_label": session_snap.label,
            "unknown_calendar_guard_active": session_snap.state == SessionState.UNKNOWN,
            "holiday_guard_active": session_snap.state
            in {SessionState.CLOSED_WEEKEND, SessionState.CLOSED_HOLIDAY},
            "calendar_source": app.state.calendar.source,
            "job_statuses": job_statuses,
            "recent_runs": runs,
        }

    @app.get("/api/reports/latest")
    def latest_reports(limit: int = 15):
        ov = market_overview()
        return {
            "reports": ov["reports"],
            "history": app.state.store.list_market_reports(limit=limit),
        }

    @app.get("/api/chart/drawings")
    def get_chart_drawings(
        exchange: str = "NSE",
        tradingsymbol: str = "NIFTY 50",
        timeframe: str = "5m",
    ):
        tf = timeframe if timeframe in VALID_TIMEFRAMES else "5m"
        rows = app.state.store.list_chart_drawings(
            exchange=exchange.strip().upper(),
            tradingsymbol=tradingsymbol.strip().upper(),
            timeframe=tf,
        )
        return {"drawings": rows}

    @app.post("/api/chart/drawings")
    def save_chart_drawing_route(body: ChartDrawingIn):
        if body.kind not in {"trendline", "horizontal", "fibonacci", "rectangle"}:
            raise HTTPException(status_code=400, detail="Unsupported drawing kind")
        saved = app.state.store.save_chart_drawing(body.model_dump())
        return {"drawing": saved}

    @app.delete("/api/chart/drawings/{drawing_id}")
    def delete_chart_drawing_route(drawing_id: str):
        deleted = app.state.store.delete_chart_drawing(drawing_id)
        return {"deleted": deleted, "id": drawing_id}

    @app.get("/api/alerts")
    def list_alerts_route(unread_only: bool = False, limit: int = 50):
        _sync_system_alerts(app)
        alerts = app.state.store.list_in_app_alerts(unread_only=unread_only, limit=limit)
        rules = app.state.store.list_price_alert_rules()
        unread_count = len(app.state.store.list_in_app_alerts(unread_only=True, limit=200))
        return {
            "channel": "IN_APP_ONLY",
            "alerts": alerts,
            "rules": rules,
            "unread_count": unread_count,
        }

    @app.post("/api/alerts/rules")
    def create_alert_rule_route(body: PriceAlertRuleIn):
        cond = body.condition.strip().lower()
        if cond not in {"above", "below"}:
            raise HTTPException(status_code=400, detail="condition must be above or below")
        target = Decimal(body.target_price)
        if target <= 0:
            raise HTTPException(status_code=400, detail="target_price must be positive")
        rule = app.state.store.create_price_alert_rule(
            exchange=body.exchange.strip().upper(),
            tradingsymbol=body.tradingsymbol.strip().upper(),
            condition=cond,
            target_price=target,
            now=_now(app),
        )
        return {"rule": rule}

    @app.delete("/api/alerts/rules/{rule_id}")
    def delete_alert_rule_route(rule_id: int):
        deleted = app.state.store.delete_price_alert_rule(rule_id)
        return {"deleted": deleted, "id": rule_id}

    @app.post("/api/alerts/{alert_id}/ack")
    def ack_alert_route(alert_id: int):
        ok = app.state.store.acknowledge_in_app_alert(alert_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Alert not found")
        return {"ok": True, "id": alert_id}

    @app.get("/api/options/config")
    def options_config_route():
        cfg = load_options_config()
        has_live_chain = (
            app.state.provider.status().connected
            and callable(getattr(app.state.provider, "option_chain", None))
        )
        return {
            **cfg,
            "chain_feed_status": "ACTIVE" if has_live_chain else "UNAVAILABLE",
            "chain_feed_reason": (
                f"Live {app.state.provider.name.upper()} option chain "
                "(LTP, OI & Greeks) is active."
                if has_live_chain
                else (
                    "Live NSE/BSE option chain feed is UNAVAILABLE in current provider mode; "
                    "use the BSM & Payoff math calculator or supply chain rows."
                )
            ),
        }

    @app.get("/api/options/chain/live")
    def options_chain_live_route(
        exchange: str = "NSE",
        tradingsymbol: str = "NIFTY 50",
    ):
        ex_clean = exchange.strip().upper()
        sym_clean = tradingsymbol.strip().upper()
        chain_fn = getattr(app.state.provider, "option_chain", None)
        if not app.state.provider.status().connected or not callable(chain_fn):
            return {"status": "UNAVAILABLE", "rows": [], "expiry": None}
        now = _now(app)
        exp_info = next_index_expiry(sym_clean, now=now)
        try:
            payload = chain_fn(ex_clean, sym_clean, str(exp_info["expiry_date"]))
        except Exception as exc:
            return {"status": "UNAVAILABLE", "reason": str(exc), "rows": [], "expiry": exp_info}
        strikes = payload.get("strikes") if isinstance(payload, dict) else None
        underlying_ltp = payload.get("underlying_ltp") if isinstance(payload, dict) else None
        if not isinstance(strikes, dict):
            return {"status": "UNAVAILABLE", "rows": [], "expiry": exp_info}
        parsed_rows = []
        for k, legs in strikes.items():
            try:
                strike_val = float(k)
            except (TypeError, ValueError):
                continue
            if not isinstance(legs, dict):
                continue
            ce = legs.get("CE") if isinstance(legs.get("CE"), dict) else {}
            pe = legs.get("PE") if isinstance(legs.get("PE"), dict) else {}
            ce_g = ce.get("greeks") if isinstance(ce.get("greeks"), dict) else {}
            pe_g = pe.get("greeks") if isinstance(pe.get("greeks"), dict) else {}
            parsed_rows.append(
                {
                    "strike": strike_val,
                    "call_ltp": ce.get("ltp"),
                    "call_oi": ce.get("open_interest") or 0,
                    "call_iv": ce_g.get("iv"),
                    "put_ltp": pe.get("ltp"),
                    "put_oi": pe.get("open_interest") or 0,
                    "put_iv": pe_g.get("iv"),
                }
            )
        parsed_rows.sort(key=lambda r: r["strike"])
        if underlying_ltp is not None and parsed_rows:
            spot_f = float(underlying_ltp)
            atm_idx = min(
                range(len(parsed_rows)),
                key=lambda i: abs(parsed_rows[i]["strike"] - spot_f),
            )
            lo = max(0, atm_idx - 5)
            hi = min(len(parsed_rows), atm_idx + 6)
            window_rows = parsed_rows[lo:hi]
        else:
            window_rows = parsed_rows[:11]
        return {
            "status": "LIVE",
            "exchange": ex_clean,
            "tradingsymbol": sym_clean,
            "underlying_ltp": underlying_ltp,
            "expiry": exp_info,
            "rows": window_rows,
        }

    @app.post("/api/options/analyze")
    def options_analyze_route(body: OptionsAnalyzeIn):
        cfg = load_options_config()
        rate = float(
            body.risk_free_rate if body.risk_free_rate is not None else cfg["risk_free_rate"]
        )
        div = float(
            body.dividend_yield if body.dividend_yield is not None else cfg["dividend_yield"]
        )
        basis = int(cfg.get("day_count_basis", 365))
        ttm_years = max(0.0, float(body.days_to_expiry) / float(basis))
        opt = body.option_type.strip().upper()
        if opt not in {"CE", "PE"}:
            raise HTTPException(status_code=400, detail="option_type must be CE or PE")
        if body.spot <= 0 or body.strike <= 0:
            raise HTTPException(status_code=400, detail="spot and strike must be positive")

        iv_result = None
        vol = float(body.volatility if body.volatility is not None else 0.16)
        if body.market_price is not None:
            iv_cfg = cfg.get("iv_solver", {})
            iv_result = implied_volatility(
                market_price=float(body.market_price),
                spot=float(body.spot),
                strike=float(body.strike),
                ttm_years=ttm_years,
                rate=rate,
                option_type=opt,  # type: ignore[arg-type]
                dividend_yield=div,
                min_vol=float(iv_cfg.get("min_vol", 1e-4)),
                max_vol=float(iv_cfg.get("max_vol", 5.0)),
                tol=float(iv_cfg.get("tolerance", 1e-6)),
                max_iter=int(iv_cfg.get("max_iterations", 100)),
            )
            if iv_result["status"] == "OK" and iv_result["iv"] is not None:
                vol = float(iv_result["iv"])

        greeks = bsm_greeks(
            spot=float(body.spot),
            strike=float(body.strike),
            ttm_years=ttm_years,
            rate=rate,
            vol=vol,
            option_type=opt,  # type: ignore[arg-type]
            dividend_yield=div,
            day_count_basis=basis,
        )
        provenance = merge_greek_provenance(
            computed={**greeks, "iv": round(vol, 6)},
            provider_greeks=body.provider_greeks,
            provider_name=body.provider_name,
        )
        payoff = (
            compute_payoff_summary(
                legs=[leg.model_dump() for leg in body.legs],
                spot=float(body.spot),
                lot_size=max(1, int(body.lot_size)),
            )
            if body.legs
            else None
        )
        return {
            "status": "OK",
            "exercise_style": "EUROPEAN",
            "ttm_years": round(ttm_years, 6),
            "rate": rate,
            "dividend_yield": div,
            "volatility_used": round(vol, 6),
            "iv": iv_result,
            "greeks": greeks,
            "provenance": provenance,
            "payoff": payoff,
            "disclosures": cfg["disclosures"],
        }

    @app.post("/api/options/chain/summary")
    def options_chain_summary_route(body: OptionsChainSummaryIn):
        cfg = load_options_config()
        pcr = compute_pcr(body.rows)
        oi_change = compute_oi_change(body.rows)
        max_pain = compute_max_pain(body.rows)
        return {
            "status": "OK" if body.rows else "UNAVAILABLE",
            "pcr": pcr,
            "oi_change": oi_change,
            "max_pain": max_pain,
            "disclosures": cfg["disclosures"],
        }

    def _evaluate_verified_tip(
        exchange: str,
        tradingsymbol: str,
        timeframe: str,
        mode: str,
        allow_simulated: bool,
        allow_moderate_risk: bool = False,
    ) -> dict:
        if timeframe not in VALID_TIMEFRAMES:
            raise HTTPException(status_code=400, detail="Unsupported timeframe")
        ex_clean = exchange.strip().upper()
        sym_clean = tradingsymbol.strip().upper()
        now = _now(app)
        session_snap = evaluate_session(now, app.state.calendar)
        primary = _compute_analysis_payload(app, ex_clean, sym_clean, timeframe)

        htf = HIGHER_TIMEFRAME_MAP.get(timeframe)
        htf_trend: str | None = None
        if htf and htf in VALID_TIMEFRAMES:
            htf_payload = _compute_analysis_payload(app, ex_clean, sym_clean, htf)
            htf_struct = str(htf_payload.get("structure", {}).get("trend") or "").lower()
            htf_inds = htf_payload.get("indicators", {})
            htf_st = htf_inds.get("supertrend", {}).get("direction")
            htf_macd_raw = htf_inds.get("macd", {}).get("histogram")
            try:
                htf_macd_h = float(htf_macd_raw) if htf_macd_raw is not None else None
            except (TypeError, ValueError):
                htf_macd_h = None
            if (
                htf_struct in ("bullish", "uptrend")
                and htf_st == "bearish"
                and htf_macd_h is not None
                and htf_macd_h < 0
            ):
                htf_trend = "bearish"
            elif (
                htf_struct in ("bearish", "downtrend")
                and htf_st == "bullish"
                and htf_macd_h is not None
                and htf_macd_h > 0
            ):
                htf_trend = "bullish"
            else:
                htf_trend = htf_struct or None

        quote = app.state.live_quotes.get((ex_clean, sym_clean)) or app.state.store.load_quotes(
            [(ex_clean, sym_clean)]
        ).get((ex_clean, sym_clean))
        spot: float | None = (
            float(quote.last_price)
            if quote is not None and quote.last_price is not None
            else None
        )
        if spot is None and primary["bar_count"] > 0:
            row = app.state.store.get(ex_clean, sym_clean)
            if row is not None and row.instrument_token is not None:
                bars = _load_or_build_candles(
                    app.state.store,
                    app.state.provider,
                    row.id,
                    row.instrument_token,
                    timeframe,
                    _default_start(now, timeframe),
                    now,
                )
                if bars and bars[-1].close is not None:
                    spot = float(bars[-1].close)

        events_ctx: dict | None = None
        news_ctx: dict | None = None
        try:
            outlook_res = _run_outlook_eval(ex_clean, sym_clean, "intraday", persist=False)
            ctx = outlook_res.get("context", {})
            events_ctx = ctx.get("events")
            news_ctx = ctx.get("news_tilt")
        except HTTPException:
            events_ctx = None
            news_ctx = None

        opt_cfg = load_options_config()
        chain_lookup = getattr(app.state.provider, "option_contract_quote", None)
        return verify_tip_candidate(
            exchange=ex_clean,
            tradingsymbol=sym_clean,
            timeframe=timeframe,
            mode=mode,
            spot=spot,
            freshness=primary["freshness"],
            session_state=session_snap.state.value,
            bar_count=primary["bar_count"],
            indicators=primary["indicators"],
            structure=primary["structure"],
            higher_tf_trend=htf_trend,
            events=events_ctx,
            news_tilt=news_ctx,
            option_rate=float(opt_cfg["risk_free_rate"]),
            allow_simulated=allow_simulated,
            allow_moderate_risk=allow_moderate_risk,
            now=now.astimezone(IST),
            option_chain_lookup=chain_lookup if callable(chain_lookup) else None,
        )

    @app.post("/api/tips/verify")
    def verify_tip_route(body: TipVerifyIn):
        return _evaluate_verified_tip(
            body.exchange,
            body.tradingsymbol,
            body.timeframe,
            body.mode,
            body.allow_simulated,
            body.allow_moderate_risk,
        )

    @app.post("/api/tips/scan-indices")
    def scan_indices_tips_route(body: TipScanIn):
        results = [
            _evaluate_verified_tip(
                ex,
                sym,
                body.timeframe,
                body.mode,
                body.allow_simulated,
                body.allow_moderate_risk,
            )
            for ex, sym in HEADLINE_INDICES
        ]
        verified_count = sum(1 for item in results if item["tip"] is not None)
        return {
            "results": results,
            "verified_count": verified_count,
            "no_call_count": len(results) - verified_count,
            "disclaimer": TIPS_DISCLAIMER,
        }

    @app.get("/auth/groww/refresh")
    @app.post("/auth/groww/refresh")
    def groww_refresh():
        current = app.state.provider
        if not isinstance(current, GrowwProvider):
            raise HTTPException(status_code=400, detail="DATA_PROVIDER is not groww")
        if not current.api_key or not current.api_secret:
            raise HTTPException(status_code=400, detail="Groww API key/secret not configured")
        now = _now(app)
        try:
            token, expiry = current.authenticate(now)
        except Exception as exc:
            current.last_error = str(exc)
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if app.state.settings.app_secret:
            blob = encrypt_token(app.state.settings.app_secret, token)
            app.state.store.save_session("groww", "groww", blob, now, expiry)
        _bootstrap(app.state.store, current)
        return RedirectResponse(app.state.settings.frontend_origin)

    @app.get("/auth/kite/login")
    def kite_login():
        current = app.state.provider
        if not isinstance(current, KiteProvider):
            raise HTTPException(status_code=400, detail="DATA_PROVIDER is not kite")
        if not current.api_key or not current.api_secret:
            raise HTTPException(status_code=400, detail="Kite API key is not configured")
        return RedirectResponse(current.login_url())

    @app.get("/callback")
    def kite_callback(request_token: str = "", status: str = ""):
        current = app.state.provider
        if not isinstance(current, KiteProvider):
            raise HTTPException(status_code=400, detail="DATA_PROVIDER is not kite")
        if status != "success" or not request_token:
            raise HTTPException(status_code=400, detail="Kite login was not completed")
        token, user_id, expiry = current.exchange(request_token)
        blob = encrypt_token(app.state.settings.app_secret, token)
        now = _now(app)
        app.state.store.save_session("kite", user_id, blob, now, expiry)
        log.info("Kite session stored for user %s until %s", user_id, expiry.isoformat())
        _bootstrap(app.state.store, current)
        _start_provider_stream(app)
        return RedirectResponse(app.state.settings.frontend_origin)

    @app.websocket("/ws/market")
    async def market_ws(socket: WebSocket):
        await socket.accept()
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        app.state.hub.clients.add(queue)
        try:
            session_snap, cards, watch = dashboard_rows(
                app.state.store,
                app.state.provider,
                app.state.settings,
                app.state.calendar,
                live_cache=app.state.live_quotes, now=_now(app),
            )
            await socket.send_json(
                {
                    "type": "snapshot",
                    "session": {
                        "state": session_snap.state.value,
                        "label": session_snap.label,
                        "allows_live": session_snap.allows_live,
                        "detail": session_snap.detail,
                        "calendar": app.state.calendar.source,
                    },
                    "indices": [row for row in cards if row["role"] == "headline"],
                    "sectors": [row for row in cards if row["role"] == "sector"],
                    "watchlist": watch,
                }
            )
            while True:
                message = await queue.get()
                await socket.send_json(message)
        except WebSocketDisconnect:
            return
        finally:
            app.state.hub.clients.discard(queue)

    return app


def _split_instrument(exchange: str, tradingsymbol: str, instrument: str) -> tuple[str, str]:
    if instrument and ":" in instrument:
        ex_part, sym_part = instrument.split(":", 1)
    else:
        ex_part, sym_part = exchange, tradingsymbol
    return ex_part.strip().upper(), sym_part.strip().upper()


def _default_start(end: datetime, timeframe: str) -> datetime:
    if timeframe == "1mo":
        return end - timedelta(days=1095)
    if timeframe == "1w":
        return end - timedelta(days=400)
    if timeframe == "1d":
        return end - timedelta(days=260)
    if timeframe in {"1h", "4h"}:
        return end - timedelta(days=20)
    return end - timedelta(days=5)


def _compute_analysis_payload(
    app: FastAPI, exchange: str, tradingsymbol: str, timeframe: str
) -> dict:
    row = app.state.store.get(exchange, tradingsymbol)
    now = _now(app)
    session_snap = evaluate_session(now, app.state.calendar)
    bars: list[Bar] = []
    if row is not None and row.instrument_token is not None:
        end = now
        start = _default_start(end, timeframe)
        bars = _load_or_build_candles(
            app.state.store,
            app.state.provider,
            row.id,
            row.instrument_token,
            timeframe,
            start,
            end,
        )

    indicators = compute_indicators(bars)
    structure = analyze_structure(bars)
    overlays = compute_overlays(bars)
    latest_quote = app.state.live_quotes.get((exchange, tradingsymbol))
    if latest_quote is None:
        latest_quote = app.state.store.load_quotes([(exchange, tradingsymbol)]).get(
            (exchange, tradingsymbol)
        )
    source = latest_quote.source if latest_quote else (bars[-1].source if bars else None)
    kind = "index" if any(
        item.exchange == exchange and item.tradingsymbol == tradingsymbol
        for item in resolve(app.state.store.symbol_map())
    ) else "equity"
    quote_ts = (
        latest_quote.exchange_timestamp
        if latest_quote
        else (bars[-1].open_time if bars else None)
    )
    freshness = (
        classify(
            now,
            quote_ts,
            session=session_snap,
            kind=kind,
            provider_connected=app.state.provider.status().connected,
            source=source or "unknown",
            stale_index_seconds=app.state.settings.stale_index_seconds,
            stale_equity_seconds=app.state.settings.stale_equity_seconds,
            unavailable_seconds=app.state.settings.unavailable_seconds,
        )
        if bars or latest_quote
        else "UNAVAILABLE"
    )
    if row is not None and bars:
        app.state.store.save_indicator_snapshot(
            row.id,
            timeframe,
            bars[-1].open_time,
            "bundle",
            {"timeframe": timeframe},
            indicators,
            source or "unknown",
            freshness,
        )
    return {
        "exchange": exchange,
        "tradingsymbol": tradingsymbol,
        "timeframe": timeframe,
        "bar_count": len([b for b in bars if not b.is_gap]),
        "as_of": bars[-1].open_time.isoformat() if bars else None,
        "source": source,
        "freshness": freshness,
        "indicators": indicators,
        "structure": asdict(structure),
        "overlays": overlays,
    }


def _llm_status_label(client: LLMClient | SafeLLMRouter | None) -> str:
    if client is None:
        return "LLM not configured"
    if isinstance(client, SafeLLMRouter):
        return client.status_label
    return "ACTIVE"


def _enriched_news(
    app: FastAPI,
    *,
    limit: int = 30,
    allow_llm: bool = False,
) -> list[dict]:
    now = _now(app).astimezone(UTC)
    records = app.state.store.load_news_items(limit=limit)
    stale_h = app.state.settings.news_stale_hours
    breaking_h = app.state.news_config.breaking_max_hours
    router = app.state.llm_client if isinstance(app.state.llm_client, SafeLLMRouter) else None
    intel_map = process_news_intelligence(
        records,
        store=app.state.store,
        router=router,
        now=now,
        stale_after_hours=stale_h,
        allow_llm=allow_llm,
    )
    return [
        enrich_news_item(
            item,
            now=now,
            stale_after_hours=stale_h,
            breaking_max_hours=breaking_h,
            intelligence=intel_map.get(item.content_hash),
        )
        for item in records
    ]


def _split_news_buckets(items: list[dict]) -> dict:
    active: list[dict] = []
    excluded: list[dict] = []
    for row in items:
        reasons: list[str] = []
        if row.get("classification") == "RUMOUR" or row.get("source_tier") == "social_unverified":
            reasons.append("RUMOUR")
        if row.get("is_stale"):
            reasons.append("STALE")
        if reasons:
            excluded.append({**row, "excluded_reason": "+".join(reasons)})
        else:
            active.append({**row, "excluded_reason": None})
    return {
        "items": items,
        "active_items": active,
        "excluded_items": excluded,
    }


def _build_ai_facts(app: FastAPI, exchange: str, tradingsymbol: str, timeframe: str) -> dict:
    session_snap, cards, watch = dashboard_rows(
        app.state.store,
        app.state.provider,
        app.state.settings,
        app.state.calendar,
        live_cache=app.state.live_quotes,
        now=_now(app),
    )
    session_dict = {
        "state": session_snap.state.value,
        "label": session_snap.label,
        "allows_live": session_snap.allows_live,
        "calendar": app.state.calendar.source,
    }
    indices = [row for row in cards if row["role"] == "headline"]
    sectors = compute_sector_performance([row for row in cards if row["role"] == "sector"])
    breadth = compute_breadth_and_movers(watch)
    analysis = _compute_analysis_payload(app, exchange, tradingsymbol, timeframe)
    news_rows = [
        row
        for row in _enriched_news(app, limit=12, allow_llm=False)
        if row.get("classification") == "FACT" and not row.get("is_stale")
    ]
    return build_facts_document(
        session=session_dict,
        indices=indices,
        sectors=sectors,
        breadth=breadth,
        analysis=analysis,
        news_items=news_rows,
        risk_summary=None,
    )


def _safe_llm_client(settings: Settings, *, store=None) -> LLMClient | None:
    try:
        return build_llm_client(settings, store=store)
    except Exception as exc:
        log.warning("LLM client unavailable: %s", exc)
        return None


def _sync_system_alerts(app: FastAPI) -> None:
    now = _now(app)
    quotes_map = app.state.store.load_quotes()
    quotes_map.update(app.state.live_quotes)

    for rule in app.state.store.list_price_alert_rules():
        if not rule.get("active"):
            continue
        key = (rule["exchange"], rule["tradingsymbol"])
        q = quotes_map.get(key)
        if q is None or q.last_price is None:
            continue
        target = Decimal(str(rule["target_price"]))
        cond = rule["condition"]
        hit = (cond == "above" and q.last_price >= target) or (
            cond == "below" and q.last_price <= target
        )
        if hit:
            app.state.store.mark_price_alert_triggered(int(rule["id"]), now)
            app.state.store.create_in_app_alert(
                category="price_level",
                severity="warning",
                exchange=rule["exchange"],
                tradingsymbol=rule["tradingsymbol"],
                title=f"Price alert {rule['tradingsymbol']} {cond} {target}",
                message=f"Latest price {q.last_price} crossed target {target} (src={q.source})",
                dedupe_key=f"price_rule:{rule['id']}",
                now=now,
            )

    today = now.date()
    cfg = app.state.store.load_risk_config()
    rstate = app.state.store.load_daily_risk_state(today)
    lock = evaluate_lockout(
        rstate,
        today=today,
        max_daily_loss_inr=cfg.max_daily_loss_inr,
        max_trades_per_day=cfg.max_trades_per_day,
    )
    if not lock.can_trade:
        app.state.store.create_in_app_alert(
            category="risk_lockout",
            severity="critical",
            title=f"Risk Lockout: {lock.state}",
            message=lock.reason or "Daily trading lockout active",
            dedupe_key=f"lockout:{today.isoformat()}:{lock.state}",
            now=now,
        )

    for item in _enriched_news(app, limit=10, allow_llm=False):
        if (
            item.get("classification") == "FACT"
            and item.get("source_tier") == "official"
            and item.get("is_breaking")
            and not item.get("is_stale")
        ):
            app.state.store.create_in_app_alert(
                category="news",
                severity="info",
                title=f"Breaking {item['source']}",
                message=item["title"],
                dedupe_key=f"news:{item.get('content_hash')}",
                now=now,
            )


_TF_SECONDS: dict[str, int] = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
}


def _load_or_build_candles(
    store: MemoryStore,
    provider,
    instrument_id: int,
    instrument_token: int,
    timeframe: str,
    start: datetime,
    end: datetime,
) -> list[Bar]:
    cached = store.load_candles(instrument_id, timeframe, start, end)
    tf_sec = _TF_SECONDS.get(timeframe)
    is_live_provider = provider.name != "simulated" and provider.status().connected
    stale_cached = bool(
        cached
        and tf_sec is not None
        and is_live_provider
        and (end - cached[-1].open_time).total_seconds() > tf_sec
    )
    if cached and not stale_cached:
        return cached
    if timeframe in INTRADAY_RESAMPLE:
        minute_bars = store.load_candles(instrument_id, "1m", start, end)
        minute_stale = bool(
            minute_bars
            and is_live_provider
            and (end - minute_bars[-1].open_time).total_seconds() > 60
        )
        if (not minute_bars or minute_stale) and provider.status().connected:
            fetch_from = (
                minute_bars[-1].open_time - timedelta(minutes=2)
                if minute_bars
                else start
            )
            raw_min = provider.historical(instrument_token, fetch_from, end, "minute")
            fresh_min = _records_to_bars(raw_min)
            if fresh_min:
                store.save_candles(instrument_id, "1m", fresh_min)
                minute_bars = store.load_candles(instrument_id, "1m", start, end)
        if minute_bars:
            resampled = resample(minute_bars, timeframe)
            if resampled:
                store.save_candles(instrument_id, timeframe, resampled)
            return resampled or cached
    if timeframe in DAILY_RESAMPLE:
        daily_bars = store.load_candles(instrument_id, "1d", start, end)
        if not daily_bars and provider.status().connected:
            raw_day = provider.historical(instrument_token, start, end, "day")
            daily_bars = _records_to_bars(raw_day)
            if daily_bars:
                store.save_candles(instrument_id, "1d", daily_bars)
        if daily_bars:
            resampled = resample(daily_bars, timeframe)
            if resampled:
                store.save_candles(instrument_id, timeframe, resampled)
            return resampled
    if not provider.status().connected or timeframe not in INTERVALS:
        return cached
    fetch_from = cached[-1].open_time - timedelta(minutes=5) if cached else start
    raw = provider.historical(instrument_token, fetch_from, end, INTERVALS[timeframe])
    bars = _records_to_bars(raw)
    if bars:
        store.save_candles(instrument_id, timeframe, bars)
        return store.load_candles(instrument_id, timeframe, start, end)
    return cached


def _records_to_bars(raw) -> list[Bar]:
    return [
        Bar(
            open_time=item.open_time,
            open=item.open,
            high=item.high,
            low=item.low,
            close=item.close,
            volume=item.volume,
            is_gap=item.open is None,
            source=item.source,
        )
        for item in raw
    ]


def _now(app: FastAPI) -> datetime:
    fn = getattr(app.state, "clock", None)
    val = fn() if fn is not None else datetime.now(IST)
    return val.astimezone(IST)


def _parse_ts(text: str | None) -> datetime | None:
    if not text:
        return None
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)


def _init_provider_runtime(app: FastAPI) -> None:
    cap = resolve_provider_capability(app.state.provider)
    app.state.provider_capability = cap
    app.state.budget_manager = RequestBudgetManager(
        cap,
        store=app.state.store,
        now_fn=lambda: _now(app),
    )
    app.state.poller = UniverseQuotePoller(cap, app.state.budget_manager)


def _ensure_provider_runtime(app: FastAPI) -> tuple[object, RequestBudgetManager]:
    cap = getattr(app.state, "provider_capability", None)
    budget = getattr(app.state, "budget_manager", None)
    if cap is None or budget is None:
        _init_provider_runtime(app)
        cap = app.state.provider_capability
        budget = app.state.budget_manager
    return cap, budget


def active_subscription_plan(store: MemoryStore, provider=None) -> CapAllocation:
    requests: list[SymbolRequest] = []
    for item in resolve(store.symbol_map()):
        if item.found and item.instrument_token is not None:
            prio = (
                RequestPriority.LIVE_CRITICAL
                if item.role == "headline"
                else RequestPriority.BREADTH_POLL
            )
            requests.append(
                SymbolRequest(
                    instrument_token=item.instrument_token,
                    exchange=item.exchange,
                    tradingsymbol=item.tradingsymbol,
                    priority=prio,
                    reason_tag=item.role,
                )
            )
    vix_key = resolve_volatility_index_symbol(provider)
    if vix_key is not None:
        vix_row = store.get(*vix_key)
        if vix_row is not None and vix_row.instrument_token is not None:
            requests.append(
                SymbolRequest(
                    instrument_token=vix_row.instrument_token,
                    exchange=vix_row.exchange,
                    tradingsymbol=vix_row.tradingsymbol,
                    priority=RequestPriority.LIVE_CRITICAL,
                    reason_tag="volatility_index",
                )
            )
    for watchlist in store.list_watchlists():
        for entry in watchlist.items:
            row = store.get(entry.exchange, entry.tradingsymbol)
            if row is not None and row.instrument_token is not None:
                requests.append(
                    SymbolRequest(
                        instrument_token=row.instrument_token,
                        exchange=row.exchange,
                        tradingsymbol=row.tradingsymbol,
                        priority=RequestPriority.WATCHLIST,
                        reason_tag="watchlist",
                    )
                )
    cap_desc = resolve_provider_capability(provider)
    return enforce_symbol_cap(requests, cap_desc.max_live_symbols)


def active_subscriptions(store: MemoryStore, provider=None) -> dict[int, tuple[str, str]]:
    return active_subscription_plan(store, provider).admitted


def _start_provider_stream(app: FastAPI) -> None:
    provider = app.state.provider
    plan = active_subscription_plan(app.state.store, provider)
    app.state.cap_allocation = plan
    if not provider.can_stream():
        return
    subs = plan.admitted
    if not subs:
        return

    def on_quotes(quotes: list[QuoteRecord]) -> None:
        _handle_stream_quotes(app, quotes)

    provider.start_stream(subs, on_quotes)


def _handle_stream_quotes(app: FastAPI, quotes: list[QuoteRecord]) -> None:
    now = _now(app)
    session = evaluate_session(now, app.state.calendar)
    settings: Settings = app.state.settings
    store: MemoryStore = app.state.store
    index_keys = {(item.exchange, item.tradingsymbol) for item in resolve(store.symbol_map())}
    vix_key = resolve_volatility_index_symbol(app.state.provider)
    if vix_key is not None:
        index_keys.add(vix_key)
    tick_rows: list[tuple[int, QuoteRecord, str]] = []
    for quote in quotes:
        key = (quote.exchange, quote.tradingsymbol)
        app.state.live_quotes[key] = quote
        row = store.get(*key)
        if row is None:
            continue
        kind = "index" if key in index_keys else "equity"
        freshness = classify(
            now,
            quote.exchange_timestamp,
            session=session,
            kind=kind,
            provider_connected=True,
            source=quote.source,
            stale_index_seconds=settings.stale_index_seconds,
            stale_equity_seconds=settings.stale_equity_seconds,
            unavailable_seconds=settings.unavailable_seconds,
        )
        tick_rows.append((row.id, quote, freshness))
        if quote.last_price is not None and quote.exchange_timestamp is not None:
            closed = app.state.candle_builder.ingest(
                row.id,
                TickEvent(quote.last_price, quote.exchange_timestamp, quote.volume),
                source=quote.source,
            )
            if closed:
                store.save_candles(row.id, "1m", closed)
    if tick_rows:
        store.save_ticks(tick_rows)
    persist_quotes(
        store,
        quotes,
        now=now,
        session=session,
        settings=settings,
        provider_connected=True,
        index_keys=index_keys,
    )
    loop: asyncio.AbstractEventLoop | None = getattr(app.state, "loop", None)
    if loop is not None and not loop.is_closed():
        session_snap, cards, watch = dashboard_rows(
            store,
            app.state.provider,
            settings,
            app.state.calendar,
            live_cache=app.state.live_quotes, now=_now(app),
        )
        _cache_redis(app, cards + watch)
        asyncio.run_coroutine_threadsafe(
            app.state.hub.publish(
                {
                    "type": "snapshot",
                    "session": {
                        "state": session_snap.state.value,
                        "label": session_snap.label,
                        "allows_live": session_snap.allows_live,
                        "detail": session_snap.detail,
                        "calendar": app.state.calendar.source,
                    },
                    "indices": [row for row in cards if row["role"] == "headline"],
                    "sectors": [row for row in cards if row["role"] == "sector"],
                    "watchlist": watch,
                }
            ),
            loop,
        )


def validate_ledger_database_settings(settings: Settings) -> tuple[str, str | None]:
    """Enforce restricted outlook_writer ledger URL at startup (owner URL is migrations-only)."""
    dsn = settings.outlook_ledger_database_url.strip()
    if not dsn:
        raise RuntimeError(
            "Startup configuration error: OUTLOOK_LEDGER_DATABASE_URL is missing. "
            "App runtime ledger uses only restricted role 'outlook_writer' "
            "(owner credentials in DATABASE_URL are for migrations only). "
            "Set OUTLOOK_LEDGER_DATABASE_URL using format "
            "'postgresql://<restricted_role>:<role_password>@<host>:<port>/<dbname>'."
        )
    parsed = urlparse(dsn)
    if not parsed.scheme.startswith("postgres") or not parsed.username or not parsed.hostname:
        raise RuntimeError(
            "Startup configuration error: OUTLOOK_LEDGER_DATABASE_URL must use format "
            "'postgresql://<restricted_role>:<role_password>@<host>:<port>/<dbname>'."
        )
    if parsed.username != settings.outlook_ledger_role:
        raise RuntimeError(
            f"Startup security error: OUTLOOK_LEDGER_DATABASE_URL user "
            f"{parsed.username!r} must match restricted role {settings.outlook_ledger_role!r}; "
            "app ledger runtime uses only outlook_writer (owner credentials are migrations-only)."
        )
    owner_parsed = urlparse(settings.database_url.strip())
    if owner_parsed.username and parsed.username == owner_parsed.username:
        raise RuntimeError(
            f"Startup configuration error: OUTLOOK_LEDGER_DATABASE_URL user "
            f"{parsed.username!r} must not match DATABASE_URL owner {owner_parsed.username!r}; "
            "owner credentials are for migrations only."
        )
    pw = settings.outlook_app_password or (unquote(parsed.password) if parsed.password else None)
    return dsn, pw


def _open_store(settings: Settings) -> tuple[MemoryStore, str | None]:
    ledger_dsn, ledger_pw = validate_ledger_database_settings(settings)
    try:
        import psycopg
        from psycopg.rows import dict_row

        conn = psycopg.connect(
            settings.database_url,
            autocommit=True,
            connect_timeout=2,
            row_factory=dict_row,
        )
    except Exception as exc:
        log.warning("Database unavailable (%s). Using an in-memory store.", type(exc).__name__)
        return MemoryStore(), type(exc).__name__

    has_timescale = migrate(conn)
    owner_row = conn.execute("SELECT current_user AS role_name").fetchone()
    owner_role = str(owner_row["role_name"]) if owner_row else ""

    if ledger_pw:
        ensure_outlook_restricted_role(
            conn,
            role_name=settings.outlook_ledger_role,
            role_password=ledger_pw,
        )
    cand = psycopg.connect(
        ledger_dsn,
        autocommit=True,
        connect_timeout=2,
        row_factory=dict_row,
    )
    cand_row = cand.execute(
        """
        SELECT current_user AS role_name,
               COALESCE(r.rolsuper, false) AS is_super,
               COALESCE(r.rolcreatedb, false) AS can_createdb,
               COALESCE(r.rolcreaterole, false) AS can_createrole
        FROM pg_roles r
        WHERE r.rolname = current_user
        """
    ).fetchone()
    if cand_row is None:
        cand_row = cand.execute("SELECT current_user AS role_name").fetchone()
    cand_role = str(cand_row["role_name"]) if cand_row else ""
    is_privileged = bool(
        cand_row
        and (
            cand_row.get("is_super")
            or cand_row.get("can_createdb")
            or cand_row.get("can_createrole")
        )
    )
    bad_grants = cand.execute(
        """
        SELECT table_name, privilege_type
        FROM information_schema.role_table_grants
        WHERE grantee = current_user
          AND table_name IN ('outlook_forecasts', 'outlook_outcomes')
          AND privilege_type IN ('UPDATE', 'DELETE', 'TRUNCATE')
        """
    ).fetchall()
    if (
        cand_role != settings.outlook_ledger_role
        or cand_role == owner_role
        or is_privileged
        or bad_grants
    ):
        cand.close()
        conn.close()
        raise RuntimeError(
            f"Startup configuration error: OUTLOOK_LEDGER_DATABASE_URL authenticated as "
            f"{cand_role!r} (privileged={is_privileged}, forbidden_grants={len(bad_grants)}); "
            f"expected restricted role {settings.outlook_ledger_role!r} distinct from owner "
            f"{owner_role!r} (owner credentials are for migrations only)."
        )

    store = PostgresStore(
        conn,
        ledger_conn=cand,
        ledger_role=cand_role,
        ledger_conn_error=None,
    )
    log.info(
        "PostgreSQL ready: Outlook ledger runtime uses only %s "
        "(owner credentials are for migrations only; timescaledb=%s)",
        cand_role,
        has_timescale,
    )
    return store, None


def _redis(settings: Settings):
    try:
        import redis

        client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=1)
        client.ping()
        return client
    except Exception:
        return None


def _saved_token(store: MemoryStore, settings: Settings) -> tuple[str | None, datetime | None]:
    saved = store.load_session()
    if saved is None or not settings.app_secret:
        return None, None
    blob, expiry, _user = saved
    try:
        return decrypt_token(settings.app_secret, blob), expiry
    except Exception:
        log.warning("Stored Kite session could not be decrypted")
        return None, None


def _bootstrap(store: MemoryStore, provider) -> None:
    status = provider.status()
    if not status.connected:
        return
    try:
        store.upsert_instruments(provider.instruments())
        store.ensure_watchlist()
    except Exception:
        log.exception("Instrument sync failed")


async def _poll(app: FastAPI) -> None:
    while True:
        try:
            session_snap, cards, watch = dashboard_rows(
                app.state.store,
                app.state.provider,
                app.state.settings,
                app.state.calendar,
                live_cache=app.state.live_quotes, now=_now(app),
            )
            _cache_redis(app, cards + watch)
            await app.state.hub.publish(
                {
                    "type": "snapshot",
                    "session": {
                        "state": session_snap.state.value,
                        "label": session_snap.label,
                        "allows_live": session_snap.allows_live,
                        "detail": session_snap.detail,
                        "calendar": app.state.calendar.source,
                    },
                    "indices": [row for row in cards if row["role"] == "headline"],
                    "sectors": [row for row in cards if row["role"] == "sector"],
                    "watchlist": watch,
                }
            )
        except Exception:
            log.exception("quote poll failed")
        await asyncio.sleep(2)


def _cache_redis(app: FastAPI, rows: list[dict]) -> None:
    client = app.state.redis
    if client is None:
        return
    for row in rows:
        if row.get("last_price") is None:
            continue
        key = f"tick:latest:{row['exchange']}:{row['tradingsymbol']}"
        payload = json.dumps(row)
        client.set(key, payload)
        client.publish("ticks", payload)


app = create_app()


def _add_simulated_symbol(store: MemoryStore, exchange: str, symbol: str) -> None:
    token = 9_100_000_000 + (sum(ord(char) for char in f"{exchange}:{symbol}") % 1_000_000)
    store.upsert_instruments(
        [
            InstrumentRecord(
                exchange=exchange,
                tradingsymbol=symbol,
                name=symbol,
                instrument_token=token,
                exchange_token=None,
                instrument_type="EQ",
                segment="SIMULATED",
                tick_size=Decimal("0.05"),
                lot_size=1,
            )
        ]
    )


def _expiry_used_by_tests(now: datetime) -> datetime:
    return next_6am_ist(now)
