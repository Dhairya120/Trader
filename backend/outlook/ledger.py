"""PostgreSQL / TimescaleDB append-only Market Outlook ledger (no MemoryStore)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4


class LedgerRequiresPostgresError(RuntimeError):
    """Raised whenever Outlook ledger operations are attempted on MemoryStore."""


def require_postgres_store(store: Any) -> Any:
    if store is None or getattr(store, "kind", None) != "postgres" or not hasattr(store, "conn"):
        raise LedgerRequiresPostgresError(
            "Market Outlook append-only ledger requires real PostgreSQL/TimescaleDB "
            "(MemoryStore is disabled)."
        )
    if hasattr(store, "ledger_conn"):
        if store.ledger_conn is None:
            reason = getattr(store, "ledger_conn_error", None) or (
                "Outlook ledger requires a restricted non-owner Postgres connection "
                "(refusing table-owner role)."
            )
            raise LedgerRequiresPostgresError(reason)
        return store.ledger_conn
    return store.conn


@dataclass(frozen=True)
class ForecastCreate:
    forecast_group_id: str
    instrument_id: int | None
    exchange: str
    tradingsymbol: str
    horizon: str
    forecast_type: str  # direction | volatility
    model_name: str  # multinomial_logistic | climatology | smoothed_persistence | ...
    model_role: str  # shadow | baseline | active
    decision_time: datetime
    target_time: datetime
    model_version: str
    feature_snapshot: dict
    feature_hash: str
    feature_availability: dict
    prob_up: float | None = None
    prob_flat: float | None = None
    prob_down: float | None = None
    prob_intervals: dict | None = None
    expected_range_pct: dict | None = None
    vol_pred_abs_pct: float | None = None
    vol_pred_hl_pct: float | None = None
    news_tilt_snapshot: dict = field(default_factory=dict)
    gating_flags: dict = field(default_factory=dict)
    bias_label: str = "NO_CALL"
    no_call_reason: str | None = None
    data_freshness: str = "UNAVAILABLE"
    is_simulated: bool = False
    shadow_mode: bool = True


@dataclass(frozen=True)
class ForecastRecord:
    id: int
    forecast_group_id: str
    created_at_utc: datetime
    instrument_id: int | None
    exchange: str
    tradingsymbol: str
    horizon: str
    forecast_type: str
    model_name: str
    model_role: str
    decision_time: datetime
    target_time: datetime
    model_version: str
    feature_snapshot: dict
    feature_hash: str
    feature_availability: dict
    prob_up: float | None
    prob_flat: float | None
    prob_down: float | None
    prob_intervals: dict | None
    expected_range_pct: dict | None
    vol_pred_abs_pct: float | None
    vol_pred_hl_pct: float | None
    news_tilt_snapshot: dict
    gating_flags: dict
    bias_label: str
    no_call_reason: str | None
    data_freshness: str
    is_simulated: bool
    shadow_mode: bool


@dataclass(frozen=True)
class OutcomeCreate:
    forecast_id: int
    entry_price: float
    exit_price: float
    high_price: float | None
    low_price: float | None
    realised_return_pct: float
    realised_class: str  # UP | FLAT | DOWN
    realised_abs_return_pct: float
    realised_hl_range_pct: float | None
    source: str
    is_simulated: bool = False


@dataclass(frozen=True)
class OutcomeRecord:
    forecast_id: int
    resolved_at: datetime
    entry_price: float
    exit_price: float
    high_price: float | None
    low_price: float | None
    realised_return_pct: float
    realised_class: str
    realised_abs_return_pct: float
    realised_hl_range_pct: float | None
    source: str
    is_simulated: bool


def new_forecast_group_id() -> str:
    return str(uuid4())


def _to_dec(value: float | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(round(float(value), 6)))


def _parse_json(val: Any) -> Any:
    if val is None:
        return {}
    if isinstance(val, str):
        return json.loads(val)
    return val


def _row_to_forecast(row: dict[str, Any]) -> ForecastRecord:
    return ForecastRecord(
        id=int(row["id"]),
        forecast_group_id=str(row["forecast_group_id"]),
        created_at_utc=row["created_at_utc"],
        instrument_id=int(row["instrument_id"]) if row.get("instrument_id") is not None else None,
        exchange=str(row["exchange"]),
        tradingsymbol=str(row["tradingsymbol"]),
        horizon=str(row["horizon"]),
        forecast_type=str(row["forecast_type"]),
        model_name=str(row["model_name"]),
        model_role=str(row["model_role"]),
        decision_time=row["decision_time"],
        target_time=row["target_time"],
        model_version=str(row["model_version"]),
        feature_snapshot=_parse_json(row.get("feature_snapshot")),
        feature_hash=str(row["feature_hash"]),
        feature_availability=_parse_json(row.get("feature_availability")),
        prob_up=float(row["prob_up"]) if row.get("prob_up") is not None else None,
        prob_flat=float(row["prob_flat"]) if row.get("prob_flat") is not None else None,
        prob_down=float(row["prob_down"]) if row.get("prob_down") is not None else None,
        prob_intervals=_parse_json(row.get("prob_intervals"))
        if row.get("prob_intervals") is not None
        else None,
        expected_range_pct=_parse_json(row.get("expected_range_pct"))
        if row.get("expected_range_pct") is not None
        else None,
        vol_pred_abs_pct=float(row["vol_pred_abs_pct"])
        if row.get("vol_pred_abs_pct") is not None
        else None,
        vol_pred_hl_pct=float(row["vol_pred_hl_pct"])
        if row.get("vol_pred_hl_pct") is not None
        else None,
        news_tilt_snapshot=_parse_json(row.get("news_tilt_snapshot")),
        gating_flags=_parse_json(row.get("gating_flags")),
        bias_label=str(row["bias_label"]),
        no_call_reason=row.get("no_call_reason"),
        data_freshness=str(row["data_freshness"]),
        is_simulated=bool(row["is_simulated"]),
        shadow_mode=bool(row["shadow_mode"]),
    )


def _row_to_outcome(row: dict[str, Any]) -> OutcomeRecord:
    return OutcomeRecord(
        forecast_id=int(row["forecast_id"]),
        resolved_at=row["resolved_at"],
        entry_price=float(row["entry_price"]),
        exit_price=float(row["exit_price"]),
        high_price=float(row["high_price"]) if row.get("high_price") is not None else None,
        low_price=float(row["low_price"]) if row.get("low_price") is not None else None,
        realised_return_pct=float(row["realised_return_pct"]),
        realised_class=str(row["realised_class"]),
        realised_abs_return_pct=float(row["realised_abs_return_pct"]),
        realised_hl_range_pct=float(row["realised_hl_range_pct"])
        if row.get("realised_hl_range_pct") is not None
        else None,
        source=str(row["source"]),
        is_simulated=bool(row["is_simulated"]),
    )


def append_forecast_bundle(store: Any, entries: Sequence[ForecastCreate]) -> list[int]:
    """Insert immutable shadow model + baseline rows atomically in PostgreSQL."""
    conn = require_postgres_store(store)
    if not entries:
        return []

    sql = """
    INSERT INTO outlook_forecasts (
      forecast_group_id, instrument_id, exchange, tradingsymbol, horizon,
      forecast_type, model_name, model_role, decision_time, target_time,
      model_version, feature_snapshot, feature_hash, feature_availability,
      prob_up, prob_flat, prob_down, prob_intervals, expected_range_pct,
      vol_pred_abs_pct, vol_pred_hl_pct, news_tilt_snapshot, gating_flags,
      bias_label, no_call_reason, data_freshness, is_simulated, shadow_mode
    )
    VALUES (
      %s::uuid, %s, %s, %s, %s,
      %s, %s, %s, %s, %s,
      %s, %s::jsonb, %s, %s::jsonb,
      %s, %s, %s, %s::jsonb, %s::jsonb,
      %s, %s, %s::jsonb, %s::jsonb,
      %s, %s, %s, %s, %s
    )
    ON CONFLICT (forecast_group_id, model_name, forecast_type) DO NOTHING
    RETURNING id
    """
    inserted_ids: list[int] = []
    with conn.cursor() as cur:
        for item in entries:
            row = cur.execute(
                sql,
                (
                    item.forecast_group_id,
                    item.instrument_id,
                    item.exchange.upper(),
                    item.tradingsymbol.upper(),
                    item.horizon,
                    item.forecast_type,
                    item.model_name,
                    item.model_role,
                    item.decision_time,
                    item.target_time,
                    item.model_version,
                    json.dumps(item.feature_snapshot),
                    item.feature_hash,
                    json.dumps(item.feature_availability),
                    _to_dec(item.prob_up),
                    _to_dec(item.prob_flat),
                    _to_dec(item.prob_down),
                    json.dumps(item.prob_intervals)
                    if item.prob_intervals is not None
                    else None,
                    json.dumps(item.expected_range_pct)
                    if item.expected_range_pct is not None
                    else None,
                    _to_dec(item.vol_pred_abs_pct),
                    _to_dec(item.vol_pred_hl_pct),
                    json.dumps(item.news_tilt_snapshot),
                    json.dumps(item.gating_flags),
                    item.bias_label,
                    item.no_call_reason,
                    item.data_freshness,
                    item.is_simulated,
                    item.shadow_mode,
                ),
            ).fetchone()
            if row is not None:
                inserted_ids.append(int(row["id"]))
    return inserted_ids


def append_outcome(store: Any, outcome: OutcomeCreate) -> bool:
    """Persist resolved ground-truth outcome for a forecast row idempotently."""
    conn = require_postgres_store(store)
    cur = conn.execute(
        """
        INSERT INTO outlook_outcomes (
          forecast_id, entry_price, exit_price, high_price, low_price,
          realised_return_pct, realised_class, realised_abs_return_pct,
          realised_hl_range_pct, source, is_simulated
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (forecast_id) DO NOTHING
        """,
        (
            outcome.forecast_id,
            _to_dec(outcome.entry_price),
            _to_dec(outcome.exit_price),
            _to_dec(outcome.high_price),
            _to_dec(outcome.low_price),
            _to_dec(outcome.realised_return_pct),
            outcome.realised_class,
            _to_dec(outcome.realised_abs_return_pct),
            _to_dec(outcome.realised_hl_range_pct),
            outcome.source,
            outcome.is_simulated,
        ),
    )
    return bool(cur.rowcount)


def list_unresolved_forecasts(
    store: Any,
    *,
    as_of: datetime,
    limit: int = 200,
) -> list[ForecastRecord]:
    """Return forecasts whose target_time <= as_of and have no row in outlook_outcomes."""
    conn = require_postgres_store(store)
    rows = conn.execute(
        """
        SELECT f.*
        FROM outlook_forecasts f
        LEFT JOIN outlook_outcomes o ON o.forecast_id = f.id
        WHERE o.forecast_id IS NULL AND f.target_time <= %s
        ORDER BY f.target_time ASC, f.id ASC
        LIMIT %s
        """,
        (as_of, limit),
    ).fetchall()
    return [_row_to_forecast(row) for row in rows]


def list_forecasts(
    store: Any,
    *,
    exchange: str | None = None,
    tradingsymbol: str | None = None,
    horizon: str | None = None,
    forecast_type: str | None = None,
    model_name: str | None = None,
    limit: int = 100,
) -> list[ForecastRecord]:
    conn = require_postgres_store(store)
    clauses: list[str] = ["1=1"]
    params: list[Any] = []
    if exchange:
        clauses.append("exchange = %s")
        params.append(exchange.upper())
    if tradingsymbol:
        clauses.append("tradingsymbol = %s")
        params.append(tradingsymbol.upper())
    if horizon:
        clauses.append("horizon = %s")
        params.append(horizon)
    if forecast_type:
        clauses.append("forecast_type = %s")
        params.append(forecast_type)
    if model_name:
        clauses.append("model_name = %s")
        params.append(model_name)
    params.append(limit)
    sql = (
        f"SELECT * FROM outlook_forecasts WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at_utc DESC, id DESC LIMIT %s"
    )
    rows = conn.execute(sql, tuple(params)).fetchall()
    return [_row_to_forecast(row) for row in rows]


def list_resolved_pairs(
    store: Any,
    *,
    exchange: str | None = None,
    tradingsymbol: str | None = None,
    horizon: str | None = None,
    forecast_type: str = "direction",
    include_simulated: bool = False,
) -> tuple[list[tuple[ForecastRecord, OutcomeRecord]], int]:
    """Return joined resolved (forecast, outcome) pairs + count of excluded simulated rows."""
    conn = require_postgres_store(store)
    base_clauses = ["f.forecast_type = %s"]
    base_params: list[Any] = [forecast_type]
    if exchange:
        base_clauses.append("f.exchange = %s")
        base_params.append(exchange.upper())
    if tradingsymbol:
        base_clauses.append("f.tradingsymbol = %s")
        base_params.append(tradingsymbol.upper())
    if horizon:
        base_clauses.append("f.horizon = %s")
        base_params.append(horizon)

    where_base = " AND ".join(base_clauses)
    sim_cnt_row = conn.execute(
        f"""
        SELECT COUNT(*) AS n
        FROM outlook_forecasts f
        JOIN outlook_outcomes o ON o.forecast_id = f.id
        WHERE {where_base} AND (f.is_simulated OR o.is_simulated)
        """,
        tuple(base_params),
    ).fetchone()
    sim_excluded = int(sim_cnt_row["n"]) if sim_cnt_row else 0

    sim_filter = "" if include_simulated else "AND NOT f.is_simulated AND NOT o.is_simulated"
    rows = conn.execute(
        f"""
        SELECT f.*,
               o.forecast_id AS out_forecast_id,
               o.resolved_at AS out_resolved_at,
               o.entry_price AS out_entry_price,
               o.exit_price AS out_exit_price,
               o.high_price AS out_high_price,
               o.low_price AS out_low_price,
               o.realised_return_pct AS out_realised_return_pct,
               o.realised_class AS out_realised_class,
               o.realised_abs_return_pct AS out_realised_abs_return_pct,
               o.realised_hl_range_pct AS out_realised_hl_range_pct,
               o.source AS out_source,
               o.is_simulated AS out_is_simulated
        FROM outlook_forecasts f
        JOIN outlook_outcomes o ON o.forecast_id = f.id
        WHERE {where_base} {sim_filter}
        ORDER BY f.decision_time ASC, f.id ASC
        """,
        tuple(base_params),
    ).fetchall()

    pairs: list[tuple[ForecastRecord, OutcomeRecord]] = []
    for row in rows:
        f_rec = _row_to_forecast(row)
        o_rec = OutcomeRecord(
            forecast_id=int(row["out_forecast_id"]),
            resolved_at=row["out_resolved_at"],
            entry_price=float(row["out_entry_price"]),
            exit_price=float(row["out_exit_price"]),
            high_price=float(row["out_high_price"])
            if row.get("out_high_price") is not None
            else None,
            low_price=float(row["out_low_price"])
            if row.get("out_low_price") is not None
            else None,
            realised_return_pct=float(row["out_realised_return_pct"]),
            realised_class=str(row["out_realised_class"]),
            realised_abs_return_pct=float(row["out_realised_abs_return_pct"]),
            realised_hl_range_pct=float(row["out_realised_hl_range_pct"])
            if row.get("out_realised_hl_range_pct") is not None
            else None,
            source=str(row["out_source"]),
            is_simulated=bool(row["out_is_simulated"]),
        )
        pairs.append((f_rec, o_rec))
    return pairs, sim_excluded

