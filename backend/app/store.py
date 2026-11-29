"""Persistence. Postgres when Timescale is up; memory when it is not."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

from backtest.adjustments import CorporateActionRecord
from backtest.engine import BacktestResult
from ingest.candles import Bar
from market.session import IST
from news.ingest import NewsItemRecord
from outlook.ledger import (
    LedgerRequiresPostgresError,
    append_forecast_bundle,
    append_outcome,
    list_forecasts,
    list_resolved_pairs,
    list_unresolved_forecasts,
)
from paper.blotter import PaperTradeRecord
from paper.journal import JournalEntryRecord
from providers.base import InstrumentRecord, QuoteRecord
from risk.lockout import DailyRiskState
from setups.engine import RiskConfigData, SetupEvaluation


@dataclass
class InstrumentRow:
    id: int
    exchange: str
    tradingsymbol: str
    name: str | None
    instrument_token: int | None
    instrument_type: str | None


@dataclass
class WatchItem:
    instrument_id: int
    exchange: str
    tradingsymbol: str
    position: int


@dataclass
class Watchlist:
    id: int
    name: str
    items: list[WatchItem] = field(default_factory=list)


class MemoryStore:
    kind = "memory"

    def __init__(self) -> None:
        self.instruments: dict[tuple[str, str], InstrumentRow] = {}
        self._next_id = 1
        self.watchlists: dict[int, Watchlist] = {}
        self._next_list = 1
        self.session: tuple[bytes, datetime, str | None] | None = None
        self.candles: dict[tuple[int, str], list[Bar]] = {}
        self.quotes: dict[tuple[str, str], QuoteRecord] = {}
        self.ticks: list[tuple[int, QuoteRecord, str]] = []
        self.calendar_days: dict[date, tuple] = {}
        self.holiday_fetch_state: tuple | None = None
        self.daily_risk_dates: set[date] = set()
        self.indicator_snapshots: list[dict] = []
        self.news_items: dict[tuple[str, str], NewsItemRecord] = {}
        self.risk_config = RiskConfigData()
        self.daily_risk_states: dict[date, DailyRiskState] = {}
        self.trade_setups: list[dict] = []
        self._next_setup_id = 1
        self.paper_trades: dict[int, PaperTradeRecord] = {}
        self._next_paper_id = 1
        self.journal_entries: list[JournalEntryRecord] = []
        self._next_journal_id = 1
        self.backtest_runs: list[dict] = []
        self._next_backtest_id = 1
        self.corporate_actions: dict[int, list[CorporateActionRecord]] = {}
        self.budget_usage: dict[tuple[str, date], dict[str, int]] = {}
        self.history_gaps: list[dict] = []
        self.news_intelligence: dict[str, dict] = {}
        self.llm_cache: dict[str, dict] = {}
        self.llm_budget_usage: dict[tuple[str, date], dict[str, int]] = {}
        self.llm_audit_logs: list[dict] = []
        self._next_llm_audit_id = 1
        self.scheduler_job_runs: dict[tuple[str, str], dict] = {}
        self.market_reports: dict[tuple[date, str], dict] = {}
        self.chart_drawings: dict[str, dict] = {}
        self.price_alert_rules: dict[int, dict] = {}
        self._next_alert_rule_id = 1
        self.in_app_alerts: dict[int, dict] = {}
        self._next_alert_id = 1
        self._alert_dedupe_keys: set[str] = set()
        self.ensure_watchlist()

    def upsert_instruments(self, records: list[InstrumentRecord]) -> None:
        today = date.today()
        for record in records:
            key = (record.exchange, record.tradingsymbol)
            current = self.instruments.get(key)
            if current is None:
                current = InstrumentRow(
                    id=self._next_id,
                    exchange=record.exchange,
                    tradingsymbol=record.tradingsymbol,
                    name=record.name,
                    instrument_token=record.instrument_token,
                    instrument_type=record.instrument_type,
                )
                self._next_id += 1
                self.instruments[key] = current
            else:
                current.instrument_token = record.instrument_token
                current.name = record.name
                current.instrument_type = record.instrument_type
        del today

    def symbol_map(self) -> dict[tuple[str, str], int | None]:
        return {key: row.instrument_token for key, row in self.instruments.items()}

    def get(self, exchange: str, tradingsymbol: str) -> InstrumentRow | None:
        return self.instruments.get((exchange, tradingsymbol))

    def get_by_id(self, instrument_id: int) -> InstrumentRow | None:
        return next((row for row in self.instruments.values() if row.id == instrument_id), None)

    def search(self, query: str) -> list[InstrumentRow]:
        needle = query.strip().upper()
        if not needle:
            return []
        rows = [
            row
            for row in self.instruments.values()
            if needle in row.tradingsymbol.upper()
            or (row.name or "").upper().find(needle) >= 0
        ]
        return rows[:20]

    def ensure_watchlist(self) -> Watchlist:
        if not self.watchlists:
            watchlist = Watchlist(id=self._next_list, name="Default")
            self._next_list += 1
            self.watchlists[watchlist.id] = watchlist
        return next(iter(self.watchlists.values()))

    def list_watchlists(self) -> list[Watchlist]:
        return list(self.watchlists.values())

    def create_watchlist(self, name: str) -> Watchlist:
        clean = name.strip() or "Watchlist"
        watchlist = Watchlist(id=self._next_list, name=clean)
        self._next_list += 1
        self.watchlists[watchlist.id] = watchlist
        return watchlist

    def delete_watchlist(self, watchlist_id: int) -> None:
        self.watchlists.pop(watchlist_id, None)
        if not self.watchlists:
            self.ensure_watchlist()

    def add_item(self, watchlist_id: int, exchange: str, tradingsymbol: str) -> WatchItem:
        if watchlist_id not in self.watchlists:
            raise KeyError(f"Watchlist {watchlist_id} does not exist")
        watchlist = self.watchlists[watchlist_id]
        row = self.get(exchange, tradingsymbol)
        if row is None:
            raise KeyError(f"{exchange}:{tradingsymbol} is not in the instrument list")
        for item in watchlist.items:
            if item.instrument_id == row.id:
                return item
        item = WatchItem(row.id, row.exchange, row.tradingsymbol, len(watchlist.items))
        watchlist.items.append(item)
        return item

    def remove_item(self, watchlist_id: int, instrument_id: int) -> None:
        watchlist = self.watchlists.get(watchlist_id)
        if watchlist is None:
            return
        watchlist.items = [item for item in watchlist.items if item.instrument_id != instrument_id]

    def save_session(
        self,
        _provider: str,
        user_id: str | None,
        token: bytes,
        _created_at: datetime,
        expires_at: datetime,
    ) -> None:
        self.session = (token, expires_at, user_id)

    def load_session(self) -> tuple[bytes, datetime, str | None] | None:
        return self.session

    def invalidate_session(self, _provider: str = "kite") -> None:
        self.session = None

    def save_quote(
        self,
        instrument_id: int,
        *,
        last_price: Decimal | None,
        open_: Decimal | None,
        high: Decimal | None,
        low: Decimal | None,
        prev_close: Decimal | None,
        volume: Decimal | None,
        change: Decimal | None,
        change_pct: Decimal | None,
        source: str,
        exchange_timestamp: datetime | None,
        received_at: datetime,
        freshness: str,
    ) -> None:
        del change, change_pct, freshness
        row = self.get_by_id(instrument_id)
        if row is None:
            return
        self.quotes[(row.exchange, row.tradingsymbol)] = QuoteRecord(
            exchange=row.exchange,
            tradingsymbol=row.tradingsymbol,
            instrument_token=row.instrument_token,
            last_price=last_price,
            open=open_,
            high=high,
            low=low,
            prev_close=prev_close,
            volume=volume,
            source=source,
            exchange_timestamp=exchange_timestamp,
            received_at=received_at,
        )

    def load_quotes(
        self, keys: list[tuple[str, str]] | None = None
    ) -> dict[tuple[str, str], QuoteRecord]:
        if keys is None:
            return dict(self.quotes)
        wanted = set(keys)
        return {k: v for k, v in self.quotes.items() if k in wanted}

    def save_ticks(self, rows: list[tuple[int, QuoteRecord, str]]) -> None:
        self.ticks.extend(rows)
        if len(self.ticks) > 5000:
            self.ticks = self.ticks[-5000:]

    def save_candles(
        self,
        instrument_id: int,
        timeframe: str,
        bars: list[Bar],
        *,
        reconciled_at: datetime | None = None,
    ) -> None:
        del reconciled_at
        existing = {bar.open_time: bar for bar in self.candles.get((instrument_id, timeframe), [])}
        for bar in bars:
            existing[bar.open_time] = bar
        self.candles[(instrument_id, timeframe)] = sorted(
            existing.values(), key=lambda bar: bar.open_time
        )

    def load_candles(
        self,
        instrument_id: int,
        timeframe: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        rows = self.candles.get((instrument_id, timeframe), [])
        if start is not None:
            rows = [bar for bar in rows if bar.open_time >= start]
        if end is not None:
            rows = [bar for bar in rows if bar.open_time <= end]
        return rows

    def save_calendar_days(self, rows: list[tuple]) -> None:
        for row in rows:
            self.calendar_days[row[0]] = row

    def update_holiday_fetch_state(
        self,
        source_url: str,
        fetched_at: datetime,
        valid_until: datetime,
        last_error: str | None,
    ) -> None:
        self.holiday_fetch_state = (source_url, fetched_at, valid_until, last_error)

    def ensure_daily_risk_state(self, session_date: date) -> None:
        self.daily_risk_dates.add(session_date)

    def save_indicator_snapshot(
        self,
        instrument_id: int,
        timeframe: str,
        as_of: datetime,
        name: str,
        params: dict,
        values: dict,
        source: str,
        freshness: str,
    ) -> None:
        self.indicator_snapshots.append(
            {
                "instrument_id": instrument_id,
                "timeframe": timeframe,
                "as_of": as_of,
                "name": name,
                "params": params,
                "values": values,
                "source": source,
                "freshness": freshness,
            }
        )
        if len(self.indicator_snapshots) > 2000:
            self.indicator_snapshots = self.indicator_snapshots[-2000:]

    def save_news_items(self, items: list[NewsItemRecord]) -> int:
        existing_hashes = {item.content_hash for item in self.news_items.values()}
        inserted = 0
        for item in items:
            key = (item.source, item.url)
            if key in self.news_items or item.content_hash in existing_hashes:
                continue
            self.news_items[key] = item
            existing_hashes.add(item.content_hash)
            inserted += 1
        return inserted

    def load_news_items(self, limit: int = 50) -> list[NewsItemRecord]:
        ordered = sorted(
            self.news_items.values(),
            key=lambda item: item.published_at,
            reverse=True,
        )
        return ordered[:limit]

    def load_risk_config(self) -> RiskConfigData:
        return self.risk_config

    def save_risk_config(
        self, config: RiskConfigData, *, costs_verified_on: date | None = None
    ) -> RiskConfigData:
        del costs_verified_on
        self.risk_config = config
        return config

    def load_daily_risk_state(self, session_date: date) -> DailyRiskState:
        if session_date not in self.daily_risk_states:
            self.daily_risk_states[session_date] = DailyRiskState(session_date=session_date)
        return self.daily_risk_states[session_date]

    def save_daily_risk_state(self, state: DailyRiskState) -> None:
        self.daily_risk_states[state.session_date] = state

    def save_trade_setup(self, setup: SetupEvaluation, instrument_id: int) -> int:
        sid = self._next_setup_id
        self._next_setup_id += 1
        row = {
            "id": sid,
            "instrument_id": instrument_id,
            "exchange": setup.exchange,
            "tradingsymbol": setup.tradingsymbol,
            "style": setup.style,
            "setup_type": setup.setup_type,
            "status": setup.status,
            "no_trade_reason": setup.no_trade_reason,
            "direction": setup.direction,
            "entry_low": str(setup.entry_low) if setup.entry_low is not None else None,
            "entry_high": str(setup.entry_high) if setup.entry_high is not None else None,
            "stop_loss": str(setup.stop_loss) if setup.stop_loss is not None else None,
            "target_1": str(setup.target_1) if setup.target_1 is not None else None,
            "target_2": str(setup.target_2) if setup.target_2 is not None else None,
            "target_3": str(setup.target_3) if setup.target_3 is not None else None,
            "reward_risk": str(setup.reward_risk) if setup.reward_risk is not None else None,
            "quantity": setup.quantity,
            "max_loss_inr": str(setup.max_loss_inr) if setup.max_loss_inr is not None else None,
            "holding_period": setup.holding_period,
            "confidence_note": setup.confidence_note,
            "supporting_indicators": setup.supporting_indicators,
            "invalidation": setup.invalidation,
            "gap_risk": setup.gap_risk,
            "facts": setup.facts,
            "data_freshness": setup.data_freshness,
            "analysis_at": setup.analysis_at.isoformat(),
            "backtest_sample_size": setup.backtest_sample_size,
            "validation_status": setup.validation_status,
        }
        self.trade_setups.insert(0, row)
        self.trade_setups = self.trade_setups[:100]
        return sid

    def list_trade_setups(self, limit: int = 20) -> list[dict]:
        return self.trade_setups[:limit]

    def next_paper_trade_id(self) -> int:
        pid = self._next_paper_id
        self._next_paper_id += 1
        return pid

    def save_paper_trade(self, trade: PaperTradeRecord) -> PaperTradeRecord:
        self.paper_trades[trade.id] = trade
        return trade

    def get_paper_trade(self, trade_id: int) -> PaperTradeRecord | None:
        return self.paper_trades.get(trade_id)

    def list_paper_trades(self) -> list[PaperTradeRecord]:
        return sorted(self.paper_trades.values(), key=lambda t: t.opened_at, reverse=True)

    def add_journal_entry(
        self,
        *,
        paper_trade_id: int | None,
        session_date: date,
        instrument_id: int | None,
        tradingsymbol: str | None,
        strategy: str | None,
        notes: str | None,
        market_conditions: str | None,
        emotional_notes: str | None,
    ) -> JournalEntryRecord:
        jid = self._next_journal_id
        self._next_journal_id += 1
        rec = JournalEntryRecord(
            id=jid,
            paper_trade_id=paper_trade_id,
            session_date=session_date,
            instrument_id=instrument_id,
            tradingsymbol=tradingsymbol,
            strategy=strategy,
            notes=notes,
            market_conditions=market_conditions,
            emotional_notes=emotional_notes,
            created_at=datetime.now(IST),
        )
        self.journal_entries.insert(0, rec)
        return rec

    def list_journal_entries(self, limit: int = 50) -> list[JournalEntryRecord]:
        return self.journal_entries[:limit]

    def save_backtest_run(self, res: BacktestResult) -> int:
        bid = self._next_backtest_id
        self._next_backtest_id += 1
        row = {
            "id": bid,
            "strategy": res.strategy,
            "style": res.style,
            "exchange": res.exchange,
            "tradingsymbol": res.tradingsymbol,
            "in_sample": res.in_sample,
            "sample_size": res.sample_size,
            "min_sample_size": res.min_sample_size,
            "verdict": res.verdict,
            "profitable_claim_allowed": res.profitable_claim_allowed,
            "win_rate": str(res.win_rate) if res.win_rate is not None else None,
            "avg_win": str(res.avg_win) if res.avg_win is not None else None,
            "avg_loss": str(res.avg_loss) if res.avg_loss is not None else None,
            "profit_factor": str(res.profit_factor) if res.profit_factor is not None else None,
            "max_drawdown": str(res.max_drawdown),
            "sharpe": str(res.sharpe) if res.sharpe is not None else None,
            "net_profit": str(res.net_profit),
            "adjustment_basis": res.adjustment_basis,
            "adjustment_warning": res.adjustment_warning,
            "costs_verified_on": res.costs_verified_on,
            "regime_stats": res.regime_stats,
        }
        self.backtest_runs.insert(0, row)
        self.backtest_runs = self.backtest_runs[:50]
        return bid

    def list_backtest_runs(self, limit: int = 20) -> list[dict]:
        return self.backtest_runs[:limit]

    def save_corporate_action(self, action: CorporateActionRecord) -> None:
        rows = self.corporate_actions.setdefault(action.instrument_id, [])
        rows = [
            r
            for r in rows
            if not (r.action_type == action.action_type and r.ex_date == action.ex_date)
        ]
        rows.append(action)
        self.corporate_actions[action.instrument_id] = rows

    def list_corporate_actions(self, instrument_id: int) -> list[CorporateActionRecord]:
        return list(self.corporate_actions.get(instrument_id, []))

    def load_budget_usage(self, provider: str, usage_date: date) -> dict[str, int]:
        bucket = dict(self.budget_usage.get((provider, usage_date), {}))
        bucket["TOTAL"] = sum(v for k, v in bucket.items() if k != "TOTAL")
        return bucket

    def increment_budget_usage(
        self,
        provider: str,
        usage_date: date,
        priority: str,
        units: int = 1,
    ) -> None:
        key = (provider, usage_date)
        bucket = self.budget_usage.setdefault(key, {})
        bucket[priority] = bucket.get(priority, 0) + units

    def save_history_gaps(self, gaps) -> None:
        seen = {
            (g["instrument_id"], g["timeframe"], g["gap_start"]): idx
            for idx, g in enumerate(self.history_gaps)
        }
        for g in gaps:
            rec = {
                "instrument_id": g.instrument_id,
                "timeframe": g.timeframe,
                "gap_start": g.gap_start,
                "gap_end": g.gap_end,
                "reason": g.reason,
            }
            key = (g.instrument_id, g.timeframe, g.gap_start)
            if key in seen:
                self.history_gaps[seen[key]] = rec
            else:
                seen[key] = len(self.history_gaps)
                self.history_gaps.append(rec)

    def list_history_gaps(
        self,
        instrument_id: int | None = None,
        timeframe: str | None = None,
    ) -> list[dict]:
        rows = list(self.history_gaps)
        if instrument_id is not None:
            rows = [r for r in rows if r["instrument_id"] == instrument_id]
        if timeframe is not None:
            rows = [r for r in rows if r["timeframe"] == timeframe]
        return rows

    def append_outlook_forecasts(self, entries) -> list[int]:
        del entries
        raise LedgerRequiresPostgresError(
            "Market Outlook append-only ledger requires PostgreSQL/TimescaleDB (no MemoryStore)."
        )

    def list_unresolved_outlook_forecasts(self, *, as_of: datetime, limit: int = 200):
        del as_of, limit
        raise LedgerRequiresPostgresError(
            "Market Outlook append-only ledger requires PostgreSQL/TimescaleDB (no MemoryStore)."
        )

    def append_outlook_outcome(self, outcome) -> bool:
        del outcome
        raise LedgerRequiresPostgresError(
            "Market Outlook append-only ledger requires PostgreSQL/TimescaleDB (no MemoryStore)."
        )

    def list_outlook_forecasts(self, **kwargs):
        del kwargs
        raise LedgerRequiresPostgresError(
            "Market Outlook append-only ledger requires PostgreSQL/TimescaleDB (no MemoryStore)."
        )

    def list_resolved_outlook_pairs(self, **kwargs):
        del kwargs
        raise LedgerRequiresPostgresError(
            "Market Outlook append-only ledger requires PostgreSQL/TimescaleDB (no MemoryStore)."
        )

    def load_news_intelligence(self, content_hashes: list[str] | None = None) -> dict[str, dict]:
        if content_hashes is None:
            return {k: dict(v) for k, v in self.news_intelligence.items()}
        wanted = set(content_hashes)
        return {k: dict(v) for k, v in self.news_intelligence.items() if k in wanted}

    def save_news_intelligence(self, records: list[dict]) -> int:
        inserted = 0
        for rec in records:
            ch = str(rec["content_hash"])
            if ch in self.news_intelligence:
                continue
            self.news_intelligence[ch] = dict(rec)
            inserted += 1
        return inserted

    def load_llm_cache(self, cache_key: str) -> dict | None:
        hit = self.llm_cache.get(cache_key)
        return dict(hit) if hit is not None else None

    def save_llm_cache(
        self,
        *,
        cache_key: str,
        task_type: str,
        content_hash: str,
        provider: str,
        model: str,
        response_json: dict,
        raw_output: str,
        input_fact_ids: list[str],
    ) -> None:
        self.llm_cache[cache_key] = {
            "cache_key": cache_key,
            "task_type": task_type,
            "content_hash": content_hash,
            "provider": provider,
            "model": model,
            "response_json": dict(response_json),
            "raw_output": raw_output,
            "input_fact_ids": list(input_fact_ids),
            "created_at": datetime.now(UTC).isoformat(),
        }

    def load_llm_budget_usage(self, provider: str, usage_date: date) -> dict[str, int]:
        cur = self.llm_budget_usage.get((provider, usage_date))
        if cur is None:
            return {
                "requests_count": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "errors_count": 0,
                "fallbacks_count": 0,
                "cache_hits_count": 0,
            }
        return dict(cur)

    def record_llm_budget_usage(
        self,
        *,
        provider: str,
        usage_date: date,
        requests: int = 0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        errors: int = 0,
        fallbacks: int = 0,
        cache_hits: int = 0,
    ) -> None:
        cur = self.llm_budget_usage.setdefault(
            (provider, usage_date),
            {
                "requests_count": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "errors_count": 0,
                "fallbacks_count": 0,
                "cache_hits_count": 0,
            },
        )
        cur["requests_count"] += int(requests)
        cur["prompt_tokens"] += int(prompt_tokens)
        cur["completion_tokens"] += int(completion_tokens)
        cur["total_tokens"] += int(total_tokens)
        cur["errors_count"] += int(errors)
        cur["fallbacks_count"] += int(fallbacks)
        cur["cache_hits_count"] += int(cache_hits)

    def load_all_llm_usage(self, usage_date: date | None = None) -> list[dict]:
        rows: list[dict] = []
        for (prov, udate), stats in sorted(self.llm_budget_usage.items()):
            if usage_date is not None and udate != usage_date:
                continue
            rows.append({"provider": prov, "usage_date": udate.isoformat(), **stats})
        return rows

    def save_llm_audit_log(self, entry: dict) -> int:
        aid = self._next_llm_audit_id
        self._next_llm_audit_id += 1
        row = {
            "id": aid,
            "created_at": datetime.now(UTC).isoformat(),
            **dict(entry),
        }
        self.llm_audit_logs.insert(0, row)
        self.llm_audit_logs = self.llm_audit_logs[:500]
        return aid

    def list_llm_audit_logs(self, limit: int = 50) -> list[dict]:
        return [dict(r) for r in self.llm_audit_logs[:limit]]

    def get_scheduler_job_run(self, job_name: str, run_key: str) -> dict | None:
        row = self.scheduler_job_runs.get((job_name, run_key))
        return dict(row) if row is not None else None

    def save_scheduler_job_run(self, entry: dict) -> None:
        key = (str(entry["job_name"]), str(entry["run_key"]))
        self.scheduler_job_runs[key] = dict(entry)

    def list_scheduler_job_runs(self, limit: int = 50) -> list[dict]:
        rows = sorted(
            self.scheduler_job_runs.values(),
            key=lambda r: str(r.get("finished_at") or ""),
            reverse=True,
        )
        return [dict(r) for r in rows[:limit]]

    def save_market_report(
        self,
        *,
        report_date: date,
        kind: str,
        title: str,
        generated_at: datetime,
        session_state: str,
        payload: dict,
    ) -> None:
        self.market_reports[(report_date, kind)] = {
            "report_date": report_date.isoformat(),
            "kind": kind,
            "title": title,
            "generated_at": generated_at.isoformat(),
            "session_state": session_state,
            "payload": dict(payload),
        }

    def load_market_report(
        self,
        *,
        kind: str,
        report_date: date | None = None,
    ) -> dict | None:
        if report_date is not None:
            hit = self.market_reports.get((report_date, kind))
            return dict(hit) if hit is not None else None
        matches = [
            row
            for (_d, k), row in self.market_reports.items()
            if k == kind
        ]
        if not matches:
            return None
        matches.sort(key=lambda r: str(r.get("generated_at") or ""), reverse=True)
        return dict(matches[0])

    def list_market_reports(self, limit: int = 20) -> list[dict]:
        rows = sorted(
            self.market_reports.values(),
            key=lambda r: str(r.get("generated_at") or ""),
            reverse=True,
        )
        return [dict(r) for r in rows[:limit]]

    def list_chart_drawings(
        self,
        *,
        exchange: str,
        tradingsymbol: str,
        timeframe: str,
    ) -> list[dict]:
        ex = exchange.upper()
        sym = tradingsymbol.upper()
        rows = [
            dict(d)
            for d in self.chart_drawings.values()
            if d["exchange"] == ex
            and d["tradingsymbol"] == sym
            and d["timeframe"] == timeframe
        ]
        rows.sort(key=lambda r: str(r.get("created_at") or ""))
        return rows

    def save_chart_drawing(self, drawing: dict) -> dict:
        row = {
            "id": str(drawing["id"]),
            "exchange": str(drawing["exchange"]).upper(),
            "tradingsymbol": str(drawing["tradingsymbol"]).upper(),
            "timeframe": str(drawing["timeframe"]),
            "kind": str(drawing["kind"]),
            "points": list(drawing.get("points") or []),
            "label": str(drawing.get("label") or ""),
            "color": str(drawing.get("color") or "#60a5fa"),
            "created_at": str(drawing.get("created_at") or datetime.now(UTC).isoformat()),
        }
        self.chart_drawings[row["id"]] = row
        return dict(row)

    def delete_chart_drawing(self, drawing_id: str) -> bool:
        return self.chart_drawings.pop(drawing_id, None) is not None

    def create_price_alert_rule(
        self,
        *,
        exchange: str,
        tradingsymbol: str,
        condition: str,
        target_price: Decimal,
        now: datetime | None = None,
    ) -> dict:
        rid = self._next_alert_rule_id
        self._next_alert_rule_id += 1
        row = {
            "id": rid,
            "exchange": exchange.upper(),
            "tradingsymbol": tradingsymbol.upper(),
            "condition": condition,
            "target_price": str(target_price),
            "active": True,
            "triggered_at": None,
            "created_at": (now or datetime.now(UTC)).isoformat(),
        }
        self.price_alert_rules[rid] = row
        return dict(row)

    def list_price_alert_rules(self) -> list[dict]:
        return [
            dict(r)
            for r in sorted(
                self.price_alert_rules.values(),
                key=lambda x: int(x["id"]),
                reverse=True,
            )
        ]

    def mark_price_alert_triggered(self, rule_id: int, triggered_at: datetime) -> None:
        if rule_id in self.price_alert_rules:
            self.price_alert_rules[rule_id]["active"] = False
            self.price_alert_rules[rule_id]["triggered_at"] = triggered_at.isoformat()

    def delete_price_alert_rule(self, rule_id: int) -> bool:
        return self.price_alert_rules.pop(rule_id, None) is not None

    def create_in_app_alert(
        self,
        *,
        category: str,
        severity: str,
        title: str,
        message: str,
        exchange: str | None = None,
        tradingsymbol: str | None = None,
        dedupe_key: str | None = None,
        now: datetime | None = None,
    ) -> dict | None:
        if dedupe_key and dedupe_key in self._alert_dedupe_keys:
            return None
        aid = self._next_alert_id
        self._next_alert_id += 1
        row = {
            "id": aid,
            "category": category,
            "severity": severity,
            "exchange": exchange.upper() if exchange else None,
            "tradingsymbol": tradingsymbol.upper() if tradingsymbol else None,
            "title": title,
            "message": message,
            "acknowledged": False,
            "dedupe_key": dedupe_key,
            "created_at": (now or datetime.now(UTC)).isoformat(),
        }
        self.in_app_alerts[aid] = row
        if dedupe_key:
            self._alert_dedupe_keys.add(dedupe_key)
        return dict(row)

    def list_in_app_alerts(self, *, unread_only: bool = False, limit: int = 50) -> list[dict]:
        rows = sorted(
            self.in_app_alerts.values(),
            key=lambda x: int(x["id"]),
            reverse=True,
        )
        if unread_only:
            rows = [r for r in rows if not r["acknowledged"]]
        return [dict(r) for r in rows[:limit]]

    def acknowledge_in_app_alert(self, alert_id: int) -> bool:
        if alert_id in self.in_app_alerts:
            self.in_app_alerts[alert_id]["acknowledged"] = True
            return True
        return False


class PostgresStore(MemoryStore):
    """Same calls as memory, with core tables persisted to PostgreSQL/TimescaleDB."""

    kind = "postgres"

    def __init__(
        self,
        conn,
        *,
        ledger_conn=None,
        ledger_role: str | None = None,
        ledger_conn_error: str | None = None,
    ) -> None:
        self.conn = conn
        self.ledger_conn = ledger_conn
        self.ledger_role = ledger_role
        self.ledger_conn_error = ledger_conn_error
        super().__init__()
        self._reload_ids()

    def close(self) -> None:
        if self.ledger_conn is not None and self.ledger_conn is not self.conn:
            try:
                self.ledger_conn.close()
            except Exception:
                pass
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass

    def upsert_instruments(self, records: list[InstrumentRecord]) -> None:
        if not records:
            return
        today = date.today()
        params = [
            (
                record.exchange,
                record.tradingsymbol,
                record.name,
                record.instrument_token,
                record.exchange_token,
                record.instrument_type,
                record.segment,
                record.tick_size,
                record.lot_size,
                today,
            )
            for record in records
        ]
        with self.conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO instruments (
                  exchange, tradingsymbol, name, instrument_token, exchange_token,
                  instrument_type, segment, tick_size, lot_size, last_dump_on
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (exchange, tradingsymbol) DO UPDATE SET
                  name = EXCLUDED.name,
                  instrument_token = EXCLUDED.instrument_token,
                  exchange_token = EXCLUDED.exchange_token,
                  instrument_type = EXCLUDED.instrument_type,
                  segment = EXCLUDED.segment,
                  tick_size = EXCLUDED.tick_size,
                  lot_size = EXCLUDED.lot_size,
                  last_dump_on = EXCLUDED.last_dump_on,
                  is_active = true
                """,
                params,
            )
        self._reload_ids()

    def _reload_ids(self) -> None:
        rows = self.conn.execute(
            "SELECT id, exchange, tradingsymbol, name, instrument_token, instrument_type "
            "FROM instruments"
        ).fetchall()
        self.instruments.clear()
        for row in rows:
            item = InstrumentRow(
                id=row["id"],
                exchange=row["exchange"],
                tradingsymbol=row["tradingsymbol"],
                name=row["name"],
                instrument_token=row["instrument_token"],
                instrument_type=row["instrument_type"],
            )
            self.instruments[(item.exchange, item.tradingsymbol)] = item

    def get(self, exchange: str, tradingsymbol: str) -> InstrumentRow | None:
        cached = super().get(exchange, tradingsymbol)
        if cached is not None:
            return cached
        row = self.conn.execute(
            """
            SELECT id, exchange, tradingsymbol, name, instrument_token, instrument_type
            FROM instruments
            WHERE exchange = %s AND tradingsymbol = %s
            """,
            (exchange, tradingsymbol),
        ).fetchone()
        if row is None:
            return None
        item = InstrumentRow(
            id=row["id"],
            exchange=row["exchange"],
            tradingsymbol=row["tradingsymbol"],
            name=row["name"],
            instrument_token=row["instrument_token"],
            instrument_type=row["instrument_type"],
        )
        self.instruments[(item.exchange, item.tradingsymbol)] = item
        return item

    def get_by_id(self, instrument_id: int) -> InstrumentRow | None:
        cached = super().get_by_id(instrument_id)
        if cached is not None:
            return cached
        row = self.conn.execute(
            """
            SELECT id, exchange, tradingsymbol, name, instrument_token, instrument_type
            FROM instruments
            WHERE id = %s
            """,
            (instrument_id,),
        ).fetchone()
        if row is None:
            return None
        item = InstrumentRow(
            id=row["id"],
            exchange=row["exchange"],
            tradingsymbol=row["tradingsymbol"],
            name=row["name"],
            instrument_token=row["instrument_token"],
            instrument_type=row["instrument_type"],
        )
        self.instruments[(item.exchange, item.tradingsymbol)] = item
        return item

    def ensure_watchlist(self) -> Watchlist:
        row = self.conn.execute("SELECT id, name FROM watchlists ORDER BY id LIMIT 1").fetchone()
        if row is None:
            row = self.conn.execute(
                "INSERT INTO watchlists (name) VALUES ('Default') RETURNING id, name"
            ).fetchone()
        self._load_watchlists()
        return self.watchlists[row["id"]]

    def create_watchlist(self, name: str) -> Watchlist:
        clean = name.strip() or "Watchlist"
        row = self.conn.execute(
            "INSERT INTO watchlists (name) VALUES (%s) RETURNING id, name",
            (clean,),
        ).fetchone()
        self._load_watchlists()
        return self.watchlists[row["id"]]

    def delete_watchlist(self, watchlist_id: int) -> None:
        self.conn.execute("DELETE FROM watchlists WHERE id = %s", (watchlist_id,))
        self.ensure_watchlist()

    def _load_watchlists(self) -> None:
        self.watchlists.clear()
        lists = self.conn.execute("SELECT id, name FROM watchlists ORDER BY id").fetchall()
        for row in lists:
            self.watchlists[row["id"]] = Watchlist(id=row["id"], name=row["name"])
        items = self.conn.execute(
            """
            SELECT w.watchlist_id, w.instrument_id, w.position, i.exchange, i.tradingsymbol
            FROM watchlist_items w
            JOIN instruments i ON i.id = w.instrument_id
            ORDER BY w.position
            """
        ).fetchall()
        for row in items:
            self.watchlists[row["watchlist_id"]].items.append(
                WatchItem(
                    row["instrument_id"],
                    row["exchange"],
                    row["tradingsymbol"],
                    row["position"],
                )
            )

    def add_item(self, watchlist_id: int, exchange: str, tradingsymbol: str) -> WatchItem:
        if watchlist_id not in self.watchlists:
            raise KeyError(f"Watchlist {watchlist_id} does not exist")
        row = self.get(exchange, tradingsymbol)
        if row is None:
            raise KeyError(f"{exchange}:{tradingsymbol} is not in the instrument list")
        position = len(self.watchlists[watchlist_id].items)
        self.conn.execute(
            """
            INSERT INTO watchlist_items (watchlist_id, instrument_id, position)
            VALUES (%s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (watchlist_id, row.id, position),
        )
        self._load_watchlists()
        return next(
            item
            for item in self.watchlists[watchlist_id].items
            if item.instrument_id == row.id
        )

    def remove_item(self, watchlist_id: int, instrument_id: int) -> None:
        self.conn.execute(
            "DELETE FROM watchlist_items WHERE watchlist_id = %s AND instrument_id = %s",
            (watchlist_id, instrument_id),
        )
        self._load_watchlists()

    def save_session(
        self,
        provider: str,
        user_id: str | None,
        token: bytes,
        created_at: datetime,
        expires_at: datetime,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO provider_sessions (provider, user_id, access_token, created_at, expires_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (provider, user_id, token, created_at, expires_at),
        )
        super().save_session(provider, user_id, token, created_at, expires_at)

    def load_session(self) -> tuple[bytes, datetime, str | None] | None:
        row = self.conn.execute(
            """
            SELECT access_token, expires_at, user_id
            FROM provider_sessions
            WHERE provider = 'kite' AND invalidated_at IS NULL
            ORDER BY expires_at DESC
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            return None
        token = bytes(row["access_token"])
        self.session = (token, row["expires_at"], row["user_id"])
        return self.session

    def invalidate_session(self, provider: str = "kite") -> None:
        self.conn.execute(
            """
            UPDATE provider_sessions
            SET invalidated_at = now()
            WHERE provider = %s AND invalidated_at IS NULL
            """,
            (provider,),
        )
        super().invalidate_session(provider)

    def save_quote(
        self,
        instrument_id: int,
        *,
        last_price: Decimal | None,
        open_: Decimal | None,
        high: Decimal | None,
        low: Decimal | None,
        prev_close: Decimal | None,
        volume: Decimal | None,
        change: Decimal | None,
        change_pct: Decimal | None,
        source: str,
        exchange_timestamp: datetime | None,
        received_at: datetime,
        freshness: str,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO last_quotes (
              instrument_id, last_price, open, high, low, prev_close, volume,
              change, change_pct, source, exchange_timestamp, received_at, freshness
            )
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (instrument_id) DO UPDATE SET
              last_price = EXCLUDED.last_price,
              open = EXCLUDED.open,
              high = EXCLUDED.high,
              low = EXCLUDED.low,
              prev_close = EXCLUDED.prev_close,
              volume = EXCLUDED.volume,
              change = EXCLUDED.change,
              change_pct = EXCLUDED.change_pct,
              source = EXCLUDED.source,
              exchange_timestamp = EXCLUDED.exchange_timestamp,
              received_at = EXCLUDED.received_at,
              freshness = EXCLUDED.freshness,
              updated_at = now()
            """,
            (
                instrument_id,
                last_price,
                open_,
                high,
                low,
                prev_close,
                volume,
                change,
                change_pct,
                source,
                exchange_timestamp,
                received_at,
                freshness,
            ),
        )
        super().save_quote(
            instrument_id,
            last_price=last_price,
            open_=open_,
            high=high,
            low=low,
            prev_close=prev_close,
            volume=volume,
            change=change,
            change_pct=change_pct,
            source=source,
            exchange_timestamp=exchange_timestamp,
            received_at=received_at,
            freshness=freshness,
        )

    def load_quotes(
        self, keys: list[tuple[str, str]] | None = None
    ) -> dict[tuple[str, str], QuoteRecord]:
        rows = self.conn.execute(
            """
            SELECT i.exchange, i.tradingsymbol, i.instrument_token,
                   q.last_price, q.open, q.high, q.low, q.prev_close, q.volume,
                   q.source, q.exchange_timestamp, q.received_at
            FROM last_quotes q
            JOIN instruments i ON i.id = q.instrument_id
            """
        ).fetchall()
        out: dict[tuple[str, str], QuoteRecord] = {}
        wanted = set(keys) if keys is not None else None
        for row in rows:
            key = (row["exchange"], row["tradingsymbol"])
            if wanted is not None and key not in wanted:
                continue
            out[key] = QuoteRecord(
                exchange=row["exchange"],
                tradingsymbol=row["tradingsymbol"],
                instrument_token=row["instrument_token"],
                last_price=row["last_price"],
                open=row["open"],
                high=row["high"],
                low=row["low"],
                prev_close=row["prev_close"],
                volume=row["volume"],
                source=row["source"],
                exchange_timestamp=row["exchange_timestamp"],
                received_at=row["received_at"],
            )
        return out

    def save_ticks(self, rows: list[tuple[int, QuoteRecord, str]]) -> None:
        if not rows:
            return
        params = [
            (
                quote.received_at,
                instrument_id,
                quote.last_price,
                quote.volume,
                quote.source,
                quote.exchange_timestamp,
                freshness,
            )
            for instrument_id, quote, freshness in rows
            if quote.last_price is not None
        ]
        if not params:
            return
        with self.conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO ticks (
                  received_at, instrument_id, last_price, volume,
                  source, exchange_timestamp, freshness
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                params,
            )

    def save_candles(
        self,
        instrument_id: int,
        timeframe: str,
        bars: list[Bar],
        *,
        reconciled_at: datetime | None = None,
    ) -> None:
        if not bars:
            return
        params = [
            (
                instrument_id,
                timeframe,
                bar.open_time,
                bar.open,
                bar.high,
                bar.low,
                bar.close,
                bar.volume,
                bar.is_gap,
                bar.has_gap,
                bar.source,
                reconciled_at,
                bar.volume_freshness or ("UNAVAILABLE" if bar.volume is None else "LIVE"),
            )
            for bar in bars
        ]
        with self.conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO candles (
                  instrument_id, timeframe, open_time, open, high, low, close,
                  volume, is_gap, has_gap, source, reconciled_at, volume_freshness
                )
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (instrument_id, timeframe, open_time) DO UPDATE SET
                  open = EXCLUDED.open,
                  high = EXCLUDED.high,
                  low = EXCLUDED.low,
                  close = EXCLUDED.close,
                  volume = EXCLUDED.volume,
                  is_gap = EXCLUDED.is_gap,
                  has_gap = EXCLUDED.has_gap,
                  source = EXCLUDED.source,
                  reconciled_at = COALESCE(EXCLUDED.reconciled_at, candles.reconciled_at),
                  volume_freshness = EXCLUDED.volume_freshness
                """,
                params,
            )
        super().save_candles(instrument_id, timeframe, bars, reconciled_at=reconciled_at)

    def load_candles(
        self,
        instrument_id: int,
        timeframe: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        clauses = ["instrument_id = %s", "timeframe = %s"]
        params: list[object] = [instrument_id, timeframe]
        if start is not None:
            clauses.append("open_time >= %s")
            params.append(start)
        if end is not None:
            clauses.append("open_time <= %s")
            params.append(end)
        sql = (
            "SELECT open_time, open, high, low, close, volume, is_gap, has_gap, source, "
            "volume_freshness "
            f"FROM candles WHERE {' AND '.join(clauses)} ORDER BY open_time ASC"
        )
        rows = self.conn.execute(sql, tuple(params)).fetchall()
        return [
            Bar(
                open_time=row["open_time"],
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                volume=row["volume"],
                is_gap=row["is_gap"],
                has_gap=row["has_gap"],
                source=row["source"],
                volume_freshness=row.get("volume_freshness"),
            )
            for row in rows
        ]

    def save_calendar_days(self, rows: list[tuple]) -> None:
        if not rows:
            return
        with self.conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO market_calendar (
                  session_date, state, open_at, close_at, name, source, loaded_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (session_date) DO UPDATE SET
                  state = EXCLUDED.state,
                  open_at = EXCLUDED.open_at,
                  close_at = EXCLUDED.close_at,
                  name = EXCLUDED.name,
                  source = EXCLUDED.source,
                  loaded_at = EXCLUDED.loaded_at
                """,
                rows,
            )

    def update_holiday_fetch_state(
        self,
        source_url: str,
        fetched_at: datetime,
        valid_until: datetime,
        last_error: str | None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO holiday_fetch_state (id, source_url, fetched_at, valid_until, last_error)
            VALUES (1, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
              source_url = EXCLUDED.source_url,
              fetched_at = EXCLUDED.fetched_at,
              valid_until = EXCLUDED.valid_until,
              last_error = EXCLUDED.last_error
            """,
            (source_url, fetched_at, valid_until, last_error),
        )

    def ensure_daily_risk_state(self, session_date: date) -> None:
        self.conn.execute(
            """
            INSERT INTO daily_risk_state (session_date, realized_loss_inr, state)
            VALUES (%s, 0, 'TRADING')
            ON CONFLICT (session_date) DO NOTHING
            """,
            (session_date,),
        )

    def save_indicator_snapshot(
        self,
        instrument_id: int,
        timeframe: str,
        as_of: datetime,
        name: str,
        params: dict,
        values: dict,
        source: str,
        freshness: str,
    ) -> None:
        import json

        self.conn.execute(
            """
            INSERT INTO indicator_snapshots (
              instrument_id, timeframe, as_of, name, params, values, source, freshness
            )
            VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s)
            ON CONFLICT (instrument_id, timeframe, as_of, name, params) DO UPDATE SET
              values = EXCLUDED.values,
              source = EXCLUDED.source,
              freshness = EXCLUDED.freshness
            """,
            (
                instrument_id,
                timeframe,
                as_of,
                name,
                json.dumps(params),
                json.dumps(values),
                source,
                freshness,
            ),
        )
        super().save_indicator_snapshot(
            instrument_id, timeframe, as_of, name, params, values, source, freshness
        )

    def save_news_items(self, items: list[NewsItemRecord]) -> int:
        if not items:
            return 0
        existing = {
            row["content_hash"]
            for row in self.conn.execute("SELECT content_hash FROM news_items").fetchall()
        }
        inserted = 0
        for item in items:
            if item.content_hash in existing:
                continue
            cur = self.conn.execute(
                """
                INSERT INTO news_items (
                  source, source_tier, classification, url, title, body,
                  published_at, fetched_at, content_hash
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (source, url) DO NOTHING
                """,
                (
                    item.source,
                    item.source_tier,
                    item.classification,
                    item.url,
                    item.title,
                    item.body,
                    item.published_at,
                    item.fetched_at,
                    item.content_hash,
                ),
            )
            if cur.rowcount:
                inserted += 1
                existing.add(item.content_hash)
        super().save_news_items(items)
        return inserted

    def load_news_items(self, limit: int = 50) -> list[NewsItemRecord]:
        rows = self.conn.execute(
            """
            SELECT source, source_tier, classification, url, title, body,
                   published_at, fetched_at, content_hash
            FROM news_items
            ORDER BY published_at DESC
            LIMIT %s
            """,
            (limit,),
        ).fetchall()
        return [
            NewsItemRecord(
                source=row["source"],
                source_tier=row["source_tier"],
                classification=row["classification"],
                url=row["url"],
                title=row["title"],
                body=row["body"],
                published_at=row["published_at"],
                fetched_at=row["fetched_at"],
                content_hash=row["content_hash"],
            )
            for row in rows
        ]

    def load_risk_config(self) -> RiskConfigData:
        row = self.conn.execute(
            "SELECT capital, risk_per_trade_pct, risk_per_trade_inr, max_daily_loss_inr, "
            "max_trades_per_day, max_open_positions, min_reward_risk, style "
            "FROM risk_config WHERE id = 1"
        ).fetchone()
        if row is None:
            return self.risk_config
        return RiskConfigData(
            capital=row["capital"],
            risk_per_trade_pct=row["risk_per_trade_pct"],
            risk_per_trade_inr=row["risk_per_trade_inr"],
            max_daily_loss_inr=row["max_daily_loss_inr"],
            max_trades_per_day=row["max_trades_per_day"],
            max_open_positions=row["max_open_positions"],
            min_reward_risk=row["min_reward_risk"],
            style=row["style"],
            preferred_mode=self.risk_config.preferred_mode,
            loss_measure=self.risk_config.loss_measure,
        )

    def save_risk_config(
        self, config: RiskConfigData, *, costs_verified_on: date | None = None
    ) -> RiskConfigData:
        self.conn.execute(
            """
            INSERT INTO risk_config (
              id, capital, risk_per_trade_pct, risk_per_trade_inr, max_daily_loss_inr,
              max_trades_per_day, max_open_positions, min_reward_risk, style, costs_verified_on
            )
            VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
              capital = EXCLUDED.capital,
              risk_per_trade_pct = EXCLUDED.risk_per_trade_pct,
              risk_per_trade_inr = EXCLUDED.risk_per_trade_inr,
              max_daily_loss_inr = EXCLUDED.max_daily_loss_inr,
              max_trades_per_day = EXCLUDED.max_trades_per_day,
              max_open_positions = EXCLUDED.max_open_positions,
              min_reward_risk = EXCLUDED.min_reward_risk,
              style = EXCLUDED.style,
              costs_verified_on = EXCLUDED.costs_verified_on,
              updated_at = now()
            """,
            (
                config.capital,
                config.risk_per_trade_pct,
                config.risk_per_trade_inr,
                config.max_daily_loss_inr,
                config.max_trades_per_day,
                config.max_open_positions,
                config.min_reward_risk,
                config.style,
                costs_verified_on,
            ),
        )
        return super().save_risk_config(config, costs_verified_on=costs_verified_on)

    def load_daily_risk_state(self, session_date: date) -> DailyRiskState:
        row = self.conn.execute(
            "SELECT session_date, realized_loss_inr, state, locked_at, reason "
            "FROM daily_risk_state WHERE session_date = %s",
            (session_date,),
        ).fetchone()
        cnt = self.conn.execute(
            "SELECT COUNT(*) AS n FROM paper_trades "
            "WHERE status = 'closed' AND (closed_at AT TIME ZONE 'Asia/Kolkata')::date = %s",
            (session_date,),
        ).fetchone()
        closed_n = int(cnt["n"]) if cnt else 0
        if row is None:
            return DailyRiskState(session_date=session_date, closed_trades_count=closed_n)
        return DailyRiskState(
            session_date=row["session_date"],
            realized_loss_inr=row["realized_loss_inr"],
            closed_trades_count=closed_n,
            state=row["state"],
            locked_at=row["locked_at"],
            reason=row["reason"],
        )

    def save_daily_risk_state(self, state: DailyRiskState) -> None:
        self.conn.execute(
            """
            INSERT INTO daily_risk_state (session_date, realized_loss_inr, state, locked_at, reason)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (session_date) DO UPDATE SET
              realized_loss_inr = EXCLUDED.realized_loss_inr,
              state = EXCLUDED.state,
              locked_at = EXCLUDED.locked_at,
              reason = EXCLUDED.reason
            """,
            (
                state.session_date,
                state.realized_loss_inr,
                state.state,
                state.locked_at,
                state.reason,
            ),
        )
        super().save_daily_risk_state(state)

    def save_trade_setup(self, setup: SetupEvaluation, instrument_id: int) -> int:
        import json

        row = self.conn.execute(
            """
            INSERT INTO trade_setups (
              instrument_id, style, setup_type, status, no_trade_reason, direction,
              entry_low, entry_high, stop_loss, target_1, target_2, target_3,
              reward_risk, quantity, max_loss_inr, holding_period, confidence_note,
              invalidation, facts, data_freshness, analysis_at, backtest_sample_size
            )
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s)
            RETURNING id
            """,
            (
                instrument_id,
                setup.style,
                setup.setup_type,
                setup.status,
                setup.no_trade_reason,
                setup.direction,
                setup.entry_low,
                setup.entry_high,
                setup.stop_loss,
                setup.target_1,
                setup.target_2,
                setup.target_3,
                setup.reward_risk,
                setup.quantity,
                setup.max_loss_inr,
                setup.holding_period,
                setup.confidence_note,
                setup.invalidation,
                json.dumps(setup.facts),
                setup.data_freshness,
                setup.analysis_at,
                setup.backtest_sample_size,
            ),
        ).fetchone()
        super().save_trade_setup(setup, instrument_id)
        return int(row["id"])

    def save_corporate_action(self, action: CorporateActionRecord) -> None:
        self.conn.execute(
            """
            INSERT INTO corporate_actions (
              instrument_id, action_type, ex_date, ratio_numerator,
              ratio_denominator, cash_amount, source
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (instrument_id, action_type, ex_date) DO UPDATE SET
              ratio_numerator = EXCLUDED.ratio_numerator,
              ratio_denominator = EXCLUDED.ratio_denominator,
              cash_amount = EXCLUDED.cash_amount,
              source = EXCLUDED.source
            """,
            (
                action.instrument_id,
                action.action_type,
                action.ex_date,
                action.ratio_numerator,
                action.ratio_denominator,
                action.cash_amount,
                action.source,
            ),
        )
        super().save_corporate_action(action)

    def save_paper_trade(self, trade: PaperTradeRecord) -> PaperTradeRecord:
        existing = self.conn.execute(
            "SELECT id FROM paper_trades WHERE id = %s", (trade.id,)
        ).fetchone()
        if existing is None:
            row = self.conn.execute(
                """
                INSERT INTO paper_trades (
                  setup_id, instrument_id, status, direction, quantity, entry_price,
                  exit_price, stop_loss, target, opened_at, closed_at, pnl_inr,
                  charges_inr, price_source
                )
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                RETURNING id
                """,
                (
                    trade.setup_id,
                    trade.instrument_id,
                    trade.status,
                    trade.direction,
                    trade.quantity,
                    trade.entry_price,
                    trade.exit_price,
                    trade.stop_loss,
                    trade.target,
                    trade.opened_at,
                    trade.closed_at,
                    trade.pnl_inr,
                    trade.charges_inr,
                    trade.price_source,
                ),
            ).fetchone()
            trade = PaperTradeRecord(
                id=int(row["id"]),
                setup_id=trade.setup_id,
                instrument_id=trade.instrument_id,
                exchange=trade.exchange,
                tradingsymbol=trade.tradingsymbol,
                style=trade.style,
                setup_type=trade.setup_type,
                status=trade.status,
                direction=trade.direction,
                quantity=trade.quantity,
                entry_price=trade.entry_price,
                exit_price=trade.exit_price,
                stop_loss=trade.stop_loss,
                target=trade.target,
                opened_at=trade.opened_at,
                closed_at=trade.closed_at,
                pnl_inr=trade.pnl_inr,
                charges_inr=trade.charges_inr,
                price_source=trade.price_source,
            )
        else:
            self.conn.execute(
                """
                UPDATE paper_trades
                SET status = %s, exit_price = %s, closed_at = %s,
                    pnl_inr = %s, charges_inr = %s
                WHERE id = %s
                """,
                (
                    trade.status,
                    trade.exit_price,
                    trade.closed_at,
                    trade.pnl_inr,
                    trade.charges_inr,
                    trade.id,
                ),
            )
        return super().save_paper_trade(trade)

    def add_journal_entry(
        self,
        *,
        paper_trade_id: int | None,
        session_date: date,
        instrument_id: int | None,
        tradingsymbol: str | None,
        strategy: str | None,
        notes: str | None,
        market_conditions: str | None,
        emotional_notes: str | None,
    ) -> JournalEntryRecord:
        row = self.conn.execute(
            """
            INSERT INTO journal_entries (
              paper_trade_id, session_date, instrument_id, strategy,
              notes, market_conditions, emotional_notes
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id, created_at
            """,
            (
                paper_trade_id,
                session_date,
                instrument_id,
                strategy,
                notes,
                market_conditions,
                emotional_notes,
            ),
        ).fetchone()
        rec = JournalEntryRecord(
            id=int(row["id"]),
            paper_trade_id=paper_trade_id,
            session_date=session_date,
            instrument_id=instrument_id,
            tradingsymbol=tradingsymbol,
            strategy=strategy,
            notes=notes,
            market_conditions=market_conditions,
            emotional_notes=emotional_notes,
            created_at=row["created_at"],
        )
        self.journal_entries.insert(0, rec)
        return rec

    def save_backtest_run(self, res: BacktestResult) -> int:
        row = self.conn.execute(
            """
            INSERT INTO backtest_runs (
              strategy, params, started_at, finished_at, sample_size, win_rate,
              avg_win, avg_loss, profit_factor, max_drawdown, sharpe, net_profit,
              costs_verified_on, in_sample, notes
            )
            VALUES (%s,%s::jsonb,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING id
            """,
            (
                res.strategy,
                f'{{"style":"{res.style}","symbol":"{res.exchange}:{res.tradingsymbol}"}}',
                datetime.now(IST),
                datetime.now(IST),
                res.sample_size,
                res.win_rate,
                res.avg_win,
                res.avg_loss,
                res.profit_factor,
                res.max_drawdown,
                res.sharpe,
                res.net_profit,
                date.fromisoformat(res.costs_verified_on) if res.costs_verified_on else None,
                res.in_sample,
                res.adjustment_warning or res.verdict,
            ),
        ).fetchone()
        super().save_backtest_run(res)
        return int(row["id"])

    def append_outlook_forecasts(self, entries) -> list[int]:
        return append_forecast_bundle(self, entries)

    def list_unresolved_outlook_forecasts(self, *, as_of: datetime, limit: int = 200):
        return list_unresolved_forecasts(self, as_of=as_of, limit=limit)

    def append_outlook_outcome(self, outcome) -> bool:
        return append_outcome(self, outcome)

    def list_outlook_forecasts(self, **kwargs):
        return list_forecasts(self, **kwargs)

    def list_resolved_outlook_pairs(self, **kwargs):
        return list_resolved_pairs(self, **kwargs)

    def load_budget_usage(self, provider: str, usage_date: date) -> dict[str, int]:
        rows = self.conn.execute(
            """
            SELECT priority, count FROM provider_budget_usage
            WHERE provider = %s AND usage_date = %s
            """,
            (provider, usage_date),
        ).fetchall()
        out = {str(r["priority"]): int(r["count"]) for r in rows}
        out["TOTAL"] = sum(out.values())
        return out

    def increment_budget_usage(
        self,
        provider: str,
        usage_date: date,
        priority: str,
        units: int = 1,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO provider_budget_usage (provider, usage_date, priority, count, updated_at)
            VALUES (%s, %s, %s, %s, now())
            ON CONFLICT (provider, usage_date, priority) DO UPDATE SET
              count = provider_budget_usage.count + EXCLUDED.count,
              updated_at = now()
            """,
            (provider, usage_date, priority, units),
        )
        super().increment_budget_usage(provider, usage_date, priority, units)

    def save_history_gaps(self, gaps) -> None:
        if not gaps:
            return
        with self.conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO history_gaps (instrument_id, timeframe, gap_start, gap_end, reason)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (instrument_id, timeframe, gap_start) DO UPDATE SET
                  gap_end = EXCLUDED.gap_end,
                  reason = EXCLUDED.reason,
                  recorded_at = now()
                """,
                [
                    (g.instrument_id, g.timeframe, g.gap_start, g.gap_end, g.reason)
                    for g in gaps
                ],
            )
        super().save_history_gaps(gaps)

    def list_history_gaps(
        self,
        instrument_id: int | None = None,
        timeframe: str | None = None,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[object] = []
        if instrument_id is not None:
            clauses.append("instrument_id = %s")
            params.append(instrument_id)
        if timeframe is not None:
            clauses.append("timeframe = %s")
            params.append(timeframe)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(
            f"""
            SELECT instrument_id, timeframe, gap_start, gap_end, reason
            FROM history_gaps {where} ORDER BY gap_start ASC
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]

    def load_news_intelligence(self, content_hashes: list[str] | None = None) -> dict[str, dict]:
        if content_hashes is not None and not content_hashes:
            return {}
        if content_hashes is None:
            rows = self.conn.execute(
                """
                SELECT content_hash, event_cluster_id, explanation_source, provider, model,
                       category, affected_assets, impact_direction, sentiment, potential_impact,
                       short_term_impact, long_term_impact, explanation, surprise, horizon,
                       supporting_fact_ids, raw_output, labeled_at
                FROM news_intelligence
                """
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT content_hash, event_cluster_id, explanation_source, provider, model,
                       category, affected_assets, impact_direction, sentiment, potential_impact,
                       short_term_impact, long_term_impact, explanation, surprise, horizon,
                       supporting_fact_ids, raw_output, labeled_at
                FROM news_intelligence
                WHERE content_hash = ANY(%s)
                """,
                (list(content_hashes),),
            ).fetchall()
        out: dict[str, dict] = {}
        for row in rows:
            item = dict(row)
            if item.get("labeled_at") is not None:
                item["labeled_at"] = item["labeled_at"].isoformat()
            out[str(item["content_hash"])] = item
        return out

    def save_news_intelligence(self, records: list[dict]) -> int:
        import json

        if not records:
            return 0
        inserted = 0
        for rec in records:
            cur = self.conn.execute(
                """
                INSERT INTO news_intelligence (
                  content_hash, event_cluster_id, explanation_source, provider, model,
                  category, affected_assets, impact_direction, sentiment, potential_impact,
                  short_term_impact, long_term_impact, explanation, surprise, horizon,
                  supporting_fact_ids, raw_output
                )
                VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
                ON CONFLICT (content_hash) DO NOTHING
                """,
                (
                    rec["content_hash"],
                    rec["event_cluster_id"],
                    rec["explanation_source"],
                    rec.get("provider"),
                    rec.get("model"),
                    rec["category"],
                    json.dumps(rec.get("affected_assets") or []),
                    int(rec["impact_direction"]),
                    rec["sentiment"],
                    rec["potential_impact"],
                    rec["short_term_impact"],
                    rec["long_term_impact"],
                    rec["explanation"],
                    rec["surprise"],
                    rec["horizon"],
                    json.dumps(rec.get("supporting_fact_ids") or []),
                    rec.get("raw_output"),
                ),
            )
            if cur.rowcount:
                inserted += 1
        super().save_news_intelligence(records)
        return inserted

    def load_llm_cache(self, cache_key: str) -> dict | None:
        row = self.conn.execute(
            """
            SELECT cache_key, task_type, content_hash, provider, model,
                   response_json, raw_output, input_fact_ids, created_at
            FROM llm_response_cache
            WHERE cache_key = %s
            """,
            (cache_key,),
        ).fetchone()
        if row is None:
            return None
        out = dict(row)
        if out.get("created_at") is not None:
            out["created_at"] = out["created_at"].isoformat()
        return out

    def save_llm_cache(
        self,
        *,
        cache_key: str,
        task_type: str,
        content_hash: str,
        provider: str,
        model: str,
        response_json: dict,
        raw_output: str,
        input_fact_ids: list[str],
    ) -> None:
        import json

        self.conn.execute(
            """
            INSERT INTO llm_response_cache (
              cache_key, task_type, content_hash, provider, model,
              response_json, raw_output, input_fact_ids
            )
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s::jsonb)
            ON CONFLICT (cache_key) DO UPDATE SET
              provider = EXCLUDED.provider,
              model = EXCLUDED.model,
              response_json = EXCLUDED.response_json,
              raw_output = EXCLUDED.raw_output,
              input_fact_ids = EXCLUDED.input_fact_ids,
              created_at = now()
            """,
            (
                cache_key,
                task_type,
                content_hash,
                provider,
                model,
                json.dumps(response_json),
                raw_output,
                json.dumps(input_fact_ids),
            ),
        )
        super().save_llm_cache(
            cache_key=cache_key,
            task_type=task_type,
            content_hash=content_hash,
            provider=provider,
            model=model,
            response_json=response_json,
            raw_output=raw_output,
            input_fact_ids=input_fact_ids,
        )

    def load_llm_budget_usage(self, provider: str, usage_date: date) -> dict[str, int]:
        row = self.conn.execute(
            """
            SELECT requests_count, prompt_tokens, completion_tokens, total_tokens,
                   errors_count, fallbacks_count, cache_hits_count
            FROM llm_budget_usage
            WHERE provider = %s AND usage_date = %s
            """,
            (provider, usage_date),
        ).fetchone()
        if row is None:
            return {
                "requests_count": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "errors_count": 0,
                "fallbacks_count": 0,
                "cache_hits_count": 0,
            }
        return {k: int(v) for k, v in dict(row).items()}

    def record_llm_budget_usage(
        self,
        *,
        provider: str,
        usage_date: date,
        requests: int = 0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        errors: int = 0,
        fallbacks: int = 0,
        cache_hits: int = 0,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO llm_budget_usage (
              provider, usage_date, requests_count, prompt_tokens, completion_tokens,
              total_tokens, errors_count, fallbacks_count, cache_hits_count, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (provider, usage_date) DO UPDATE SET
              requests_count = llm_budget_usage.requests_count + EXCLUDED.requests_count,
              prompt_tokens = llm_budget_usage.prompt_tokens + EXCLUDED.prompt_tokens,
              completion_tokens = llm_budget_usage.completion_tokens + EXCLUDED.completion_tokens,
              total_tokens = llm_budget_usage.total_tokens + EXCLUDED.total_tokens,
              errors_count = llm_budget_usage.errors_count + EXCLUDED.errors_count,
              fallbacks_count = llm_budget_usage.fallbacks_count + EXCLUDED.fallbacks_count,
              cache_hits_count = llm_budget_usage.cache_hits_count + EXCLUDED.cache_hits_count,
              updated_at = now()
            """,
            (
                provider,
                usage_date,
                int(requests),
                int(prompt_tokens),
                int(completion_tokens),
                int(total_tokens),
                int(errors),
                int(fallbacks),
                int(cache_hits),
            ),
        )
        super().record_llm_budget_usage(
            provider=provider,
            usage_date=usage_date,
            requests=requests,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            errors=errors,
            fallbacks=fallbacks,
            cache_hits=cache_hits,
        )

    def load_all_llm_usage(self, usage_date: date | None = None) -> list[dict]:
        if usage_date is None:
            rows = self.conn.execute(
                """
                SELECT provider, usage_date, requests_count, prompt_tokens, completion_tokens,
                       total_tokens, errors_count, fallbacks_count, cache_hits_count
                FROM llm_budget_usage
                ORDER BY usage_date DESC, provider ASC
                """
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT provider, usage_date, requests_count, prompt_tokens, completion_tokens,
                       total_tokens, errors_count, fallbacks_count, cache_hits_count
                FROM llm_budget_usage
                WHERE usage_date = %s
                ORDER BY provider ASC
                """,
                (usage_date,),
            ).fetchall()
        out: list[dict] = []
        for row in rows:
            item = dict(row)
            item["usage_date"] = item["usage_date"].isoformat()
            out.append(item)
        return out

    def save_llm_audit_log(self, entry: dict) -> int:
        import json

        row = self.conn.execute(
            """
            INSERT INTO llm_audit_logs (
              task_type, content_hash, provider, model, fallback_from, status,
              input_fact_ids, raw_output, error_message,
              prompt_tokens, completion_tokens, total_tokens, latency_ms
            )
            VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s)
            RETURNING id
            """,
            (
                entry["task_type"],
                entry["content_hash"],
                entry["provider"],
                entry["model"],
                entry.get("fallback_from"),
                entry["status"],
                json.dumps(entry.get("input_fact_ids") or []),
                entry.get("raw_output") or "",
                entry.get("error_message"),
                entry.get("prompt_tokens"),
                entry.get("completion_tokens"),
                entry.get("total_tokens"),
                entry.get("latency_ms"),
            ),
        ).fetchone()
        super().save_llm_audit_log(entry)
        return int(row["id"])

    def list_llm_audit_logs(self, limit: int = 50) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT id, created_at, task_type, content_hash, provider, model, fallback_from,
                   status, input_fact_ids, raw_output, error_message,
                   prompt_tokens, completion_tokens, total_tokens, latency_ms
            FROM llm_audit_logs
            ORDER BY id DESC
            LIMIT %s
            """,
            (limit,),
        ).fetchall()
        out: list[dict] = []
        for row in rows:
            item = dict(row)
            if item.get("created_at") is not None:
                item["created_at"] = item["created_at"].isoformat()
            out.append(item)
        return out

    def get_scheduler_job_run(self, job_name: str, run_key: str) -> dict | None:
        row = self.conn.execute(
            """
            SELECT job_name, run_key, session_state, status,
                   started_at, finished_at, summary_json, error_message
            FROM scheduler_job_runs
            WHERE job_name = %s AND run_key = %s
            """,
            (job_name, run_key),
        ).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["started_at"] = out["started_at"].isoformat()
        out["finished_at"] = out["finished_at"].isoformat()
        return out

    def save_scheduler_job_run(self, entry: dict) -> None:
        import json

        self.conn.execute(
            """
            INSERT INTO scheduler_job_runs (
              job_name, run_key, session_state, status,
              started_at, finished_at, summary_json, error_message
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)
            ON CONFLICT (job_name, run_key) DO UPDATE SET
              session_state = EXCLUDED.session_state,
              status = EXCLUDED.status,
              started_at = EXCLUDED.started_at,
              finished_at = EXCLUDED.finished_at,
              summary_json = EXCLUDED.summary_json,
              error_message = EXCLUDED.error_message
            """,
            (
                entry["job_name"],
                entry["run_key"],
                entry["session_state"],
                entry["status"],
                entry["started_at"],
                entry["finished_at"],
                json.dumps(entry.get("summary_json") or {}),
                entry.get("error_message"),
            ),
        )
        super().save_scheduler_job_run(entry)

    def list_scheduler_job_runs(self, limit: int = 50) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT job_name, run_key, session_state, status,
                   started_at, finished_at, summary_json, error_message
            FROM scheduler_job_runs
            ORDER BY finished_at DESC
            LIMIT %s
            """,
            (limit,),
        ).fetchall()
        out: list[dict] = []
        for row in rows:
            item = dict(row)
            item["started_at"] = item["started_at"].isoformat()
            item["finished_at"] = item["finished_at"].isoformat()
            out.append(item)
        return out

    def save_market_report(
        self,
        *,
        report_date: date,
        kind: str,
        title: str,
        generated_at: datetime,
        session_state: str,
        payload: dict,
    ) -> None:
        import json

        self.conn.execute(
            """
            INSERT INTO market_reports (
              report_date, kind, title, generated_at, session_state, payload
            )
            VALUES (%s, %s, %s, %s, %s, %s::jsonb)
            ON CONFLICT (report_date, kind) DO UPDATE SET
              title = EXCLUDED.title,
              generated_at = EXCLUDED.generated_at,
              session_state = EXCLUDED.session_state,
              payload = EXCLUDED.payload
            """,
            (
                report_date,
                kind,
                title,
                generated_at,
                session_state,
                json.dumps(payload),
            ),
        )
        super().save_market_report(
            report_date=report_date,
            kind=kind,
            title=title,
            generated_at=generated_at,
            session_state=session_state,
            payload=payload,
        )

    def load_market_report(
        self,
        *,
        kind: str,
        report_date: date | None = None,
    ) -> dict | None:
        if report_date is not None:
            row = self.conn.execute(
                """
                SELECT report_date, kind, title, generated_at, session_state, payload
                FROM market_reports
                WHERE report_date = %s AND kind = %s
                """,
                (report_date, kind),
            ).fetchone()
        else:
            row = self.conn.execute(
                """
                SELECT report_date, kind, title, generated_at, session_state, payload
                FROM market_reports
                WHERE kind = %s
                ORDER BY report_date DESC, generated_at DESC
                LIMIT 1
                """,
                (kind,),
            ).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["report_date"] = out["report_date"].isoformat()
        out["generated_at"] = out["generated_at"].isoformat()
        return out

    def list_market_reports(self, limit: int = 20) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT report_date, kind, title, generated_at, session_state, payload
            FROM market_reports
            ORDER BY report_date DESC, generated_at DESC
            LIMIT %s
            """,
            (limit,),
        ).fetchall()
        out: list[dict] = []
        for row in rows:
            item = dict(row)
            item["report_date"] = item["report_date"].isoformat()
            item["generated_at"] = item["generated_at"].isoformat()
            out.append(item)
        return out

    def list_chart_drawings(
        self,
        *,
        exchange: str,
        tradingsymbol: str,
        timeframe: str,
    ) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT id, exchange, tradingsymbol, timeframe, kind, points, label, color, created_at
            FROM chart_drawings
            WHERE exchange = %s AND tradingsymbol = %s AND timeframe = %s
            ORDER BY created_at ASC
            """,
            (exchange.upper(), tradingsymbol.upper(), timeframe),
        ).fetchall()
        out: list[dict] = []
        for row in rows:
            item = dict(row)
            item["created_at"] = item["created_at"].isoformat()
            out.append(item)
        return out

    def save_chart_drawing(self, drawing: dict) -> dict:
        import json

        row = self.conn.execute(
            """
            INSERT INTO chart_drawings (
              id, exchange, tradingsymbol, timeframe, kind, points, label, color
            )
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
              points = EXCLUDED.points,
              label = EXCLUDED.label,
              color = EXCLUDED.color
            RETURNING id, exchange, tradingsymbol, timeframe, kind, points, label, color, created_at
            """,
            (
                str(drawing["id"]),
                str(drawing["exchange"]).upper(),
                str(drawing["tradingsymbol"]).upper(),
                str(drawing["timeframe"]),
                str(drawing["kind"]),
                json.dumps(drawing.get("points") or []),
                str(drawing.get("label") or ""),
                str(drawing.get("color") or "#60a5fa"),
            ),
        ).fetchone()
        out = dict(row)
        out["created_at"] = out["created_at"].isoformat()
        super().save_chart_drawing(out)
        return out

    def delete_chart_drawing(self, drawing_id: str) -> bool:
        cur = self.conn.execute("DELETE FROM chart_drawings WHERE id = %s", (drawing_id,))
        super().delete_chart_drawing(drawing_id)
        return bool(cur.rowcount)

    def create_price_alert_rule(
        self,
        *,
        exchange: str,
        tradingsymbol: str,
        condition: str,
        target_price: Decimal,
        now: datetime | None = None,
    ) -> dict:
        del now
        row = self.conn.execute(
            """
            INSERT INTO price_alert_rules (exchange, tradingsymbol, condition, target_price)
            VALUES (%s, %s, %s, %s)
            RETURNING id, exchange, tradingsymbol, condition, target_price,
                      active, triggered_at, created_at
            """,
            (exchange.upper(), tradingsymbol.upper(), condition, target_price),
        ).fetchone()
        out = dict(row)
        out["target_price"] = str(out["target_price"])
        out["triggered_at"] = out["triggered_at"].isoformat() if out["triggered_at"] else None
        out["created_at"] = out["created_at"].isoformat()
        self.price_alert_rules[int(out["id"])] = out
        return out

    def list_price_alert_rules(self) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT id, exchange, tradingsymbol, condition, target_price,
                   active, triggered_at, created_at
            FROM price_alert_rules
            ORDER BY id DESC
            """
        ).fetchall()
        out: list[dict] = []
        for row in rows:
            item = dict(row)
            item["target_price"] = str(item["target_price"])
            item["triggered_at"] = (
                item["triggered_at"].isoformat() if item["triggered_at"] else None
            )
            item["created_at"] = item["created_at"].isoformat()
            out.append(item)
        return out

    def mark_price_alert_triggered(self, rule_id: int, triggered_at: datetime) -> None:
        self.conn.execute(
            "UPDATE price_alert_rules SET active = false, triggered_at = %s WHERE id = %s",
            (triggered_at, rule_id),
        )
        super().mark_price_alert_triggered(rule_id, triggered_at)

    def delete_price_alert_rule(self, rule_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM price_alert_rules WHERE id = %s", (rule_id,))
        super().delete_price_alert_rule(rule_id)
        return bool(cur.rowcount)

    def create_in_app_alert(
        self,
        *,
        category: str,
        severity: str,
        title: str,
        message: str,
        exchange: str | None = None,
        tradingsymbol: str | None = None,
        dedupe_key: str | None = None,
        now: datetime | None = None,
    ) -> dict | None:
        del now
        if dedupe_key:
            row = self.conn.execute(
                """
                INSERT INTO in_app_alerts (
                  category, severity, exchange, tradingsymbol, title, message, dedupe_key
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (dedupe_key) DO NOTHING
                RETURNING id, category, severity, exchange, tradingsymbol,
                          title, message, acknowledged, dedupe_key, created_at
                """,
                (
                    category,
                    severity,
                    exchange.upper() if exchange else None,
                    tradingsymbol.upper() if tradingsymbol else None,
                    title,
                    message,
                    dedupe_key,
                ),
            ).fetchone()
            if row is None:
                return None
        else:
            row = self.conn.execute(
                """
                INSERT INTO in_app_alerts (
                  category, severity, exchange, tradingsymbol, title, message, dedupe_key
                )
                VALUES (%s, %s, %s, %s, %s, %s, NULL)
                RETURNING id, category, severity, exchange, tradingsymbol,
                          title, message, acknowledged, dedupe_key, created_at
                """,
                (
                    category,
                    severity,
                    exchange.upper() if exchange else None,
                    tradingsymbol.upper() if tradingsymbol else None,
                    title,
                    message,
                ),
            ).fetchone()
        out = dict(row)
        out["created_at"] = out["created_at"].isoformat()
        return out

    def list_in_app_alerts(self, *, unread_only: bool = False, limit: int = 50) -> list[dict]:
        where = "WHERE acknowledged = false" if unread_only else ""
        rows = self.conn.execute(
            f"""
            SELECT id, category, severity, exchange, tradingsymbol,
                   title, message, acknowledged, dedupe_key, created_at
            FROM in_app_alerts
            {where}
            ORDER BY id DESC
            LIMIT %s
            """,
            (limit,),
        ).fetchall()
        out: list[dict] = []
        for row in rows:
            item = dict(row)
            item["created_at"] = item["created_at"].isoformat()
            out.append(item)
        return out

    def acknowledge_in_app_alert(self, alert_id: int) -> bool:
        cur = self.conn.execute(
            "UPDATE in_app_alerts SET acknowledged = true WHERE id = %s",
            (alert_id,),
        )
        super().acknowledge_in_app_alert(alert_id)
        return bool(cur.rowcount)
