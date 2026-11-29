"""Throwaway-DB PostgreSQL / TimescaleDB verification for Stage 3 Market Outlook ledger.

Creates an isolated throwaway database (`market_verify`), runs all 8 schema,
restricted-role, immutability, resolver, and scorecard checks inside it, and
drops `market_verify` unconditionally afterwards (never touching `market`).
"""

from __future__ import annotations

import os
import secrets
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse, urlunparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import Settings
from app.main import _open_store, validate_ledger_database_settings
from app.schema import ensure_outlook_restricted_role, migrate
from app.store import PostgresStore
from ingest.candles import Bar
from market.session import IST
from outlook.ledger import (
    ForecastCreate,
    LedgerRequiresPostgresError,
    append_forecast_bundle,
    list_resolved_pairs,
    new_forecast_group_id,
)
from outlook.resolver import resolve_due_forecasts
from outlook.scorecard import load_scorecard
from providers.base import InstrumentRecord

VERIFY_DB_NAME = "market_verify"


def _replace_db(dsn: str, db_name: str) -> str:
    parsed = urlparse(dsn)
    return urlunparse((parsed.scheme, parsed.netloc, f"/{db_name}", "", "", ""))


def throwaway_verify_dsns(
    admin_dsn: str,
    ledger_dsn: str,
    verify_db: str = VERIFY_DB_NAME,
) -> tuple[str, str, str]:
    """Return (control_postgres_dsn, verify_owner_dsn, verify_ledger_dsn)."""
    if urlparse(admin_dsn).path.lstrip("/") == verify_db:
        raise ValueError(f"DATABASE_URL must not point directly at {verify_db!r}")
    return (
        _replace_db(admin_dsn, "postgres"),
        _replace_db(admin_dsn, verify_db),
        _replace_db(ledger_dsn, verify_db),
    )


def _drop_throwaway_db(control_conn, verify_db: str = VERIFY_DB_NAME) -> None:
    from psycopg import sql

    control_conn.execute(
        """
        SELECT pg_terminate_backend(pid)
        FROM pg_stat_activity
        WHERE datname = %s AND pid <> pg_backend_pid()
        """,
        (verify_db,),
    )
    control_conn.execute(
        sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(verify_db))
    )


def main() -> int:
    import psycopg
    from psycopg import errors as pg_errors
    from psycopg import sql
    from psycopg.rows import dict_row

    settings = Settings()
    if "change_me" in settings.database_url:
        print("FAILED [config]: Refusing default change_me password in DATABASE_URL")
        return 1
    try:
        app_dsn, url_pw = validate_ledger_database_settings(settings)
        control_dsn, verify_owner_dsn, verify_ledger_dsn = throwaway_verify_dsns(
            settings.database_url,
            app_dsn,
            VERIFY_DB_NAME,
        )
    except (RuntimeError, ValueError) as exc:
        print(f"FAILED [config]: {exc}")
        return 1

    try:
        control_conn = psycopg.connect(
            control_dsn,
            autocommit=True,
            connect_timeout=3,
            row_factory=dict_row,
        )
    except psycopg.Error as exc:
        print(
            "NOT VERIFIED [connect]: Cannot reach Postgres on localhost:5432 "
            f"({type(exc).__name__})"
        )
        return 2

    checks: list[tuple[str, str, str]] = []
    admin_conn = None
    app_store = None
    owner_user_row = control_conn.execute("SELECT current_user AS u").fetchone()
    owner_ident = str(owner_user_row["u"]) if owner_user_row else "trader"

    try:
        _drop_throwaway_db(control_conn, VERIFY_DB_NAME)
        try:
            control_conn.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(VERIFY_DB_NAME),
                    sql.Identifier(owner_ident),
                )
            )
        except pg_errors.InsufficientPrivilege:
            print(
                f"FAILED [create_verify_db]: Role {owner_ident!r} lacks CREATEDB privilege to "
                f"create throwaway database {VERIFY_DB_NAME!r}. Run "
                f"'ALTER ROLE {owner_ident} WITH CREATEDB;' as postgres and retry."
            )
            return 1

        admin_conn = psycopg.connect(
            verify_owner_dsn,
            autocommit=True,
            connect_timeout=3,
            row_factory=dict_row,
        )
        role_name = settings.outlook_ledger_role
        role_pw = url_pw or os.getenv("OUTLOOK_APP_PASSWORD") or secrets.token_urlsafe(24)

        try:
            has_ts = migrate(admin_conn)
            ensure_outlook_restricted_role(admin_conn, role_name=role_name, role_password=role_pw)
            mode = "TimescaleDB" if has_ts else "plain PostgreSQL 16 or newer"
            checks.append(
                ("1_schema_and_triggers", "VERIFIED", f"migrate() [{VERIFY_DB_NAME}, {mode}] ok")
            )
        except psycopg.Error as exc:
            checks.append(("1_schema_and_triggers", "FAILED", str(exc)))

        app_conn = None
        try:
            app_settings = settings.model_copy(
                update={
                    "database_url": verify_owner_dsn,
                    "outlook_app_password": role_pw,
                    "outlook_ledger_database_url": verify_ledger_dsn,
                }
            )
            opened_store, open_err = _open_store(app_settings)
            if (
                open_err
                or not isinstance(opened_store, PostgresStore)
                or opened_store.ledger_conn is None
            ):
                raise RuntimeError(
                    opened_store.ledger_conn_error
                    if isinstance(opened_store, PostgresStore) and opened_store.ledger_conn_error
                    else (open_err or "Failed to open PostgresStore with restricted ledger_conn")
                )
            app_store = opened_store
            app_conn = app_store.ledger_conn
            owner_row = admin_conn.execute("SELECT current_user AS u").fetchone()
            ledger_row = app_conn.execute("SELECT current_user AS u").fetchone()
            db_row = app_conn.execute("SELECT current_database() AS db").fetchone()
            owner_user = str(owner_row["u"]) if owner_row else ""
            ledger_user = str(ledger_row["u"]) if ledger_row else ""
            active_db = str(db_row["db"]) if db_row else ""
            if active_db != VERIFY_DB_NAME:
                raise RuntimeError(f"Expected active DB {VERIFY_DB_NAME!r}, got {active_db!r}")
            if ledger_user != role_name or ledger_user == owner_user:
                raise RuntimeError(
                    f"Expected ledger current_user={role_name!r} != owner={owner_user!r}, "
                    f"got {ledger_user!r}"
                )

            priv_rows = app_conn.execute(
                """
                SELECT table_name, privilege_type
                FROM information_schema.role_table_grants
                WHERE grantee = %s AND table_name IN ('outlook_forecasts', 'outlook_outcomes')
                ORDER BY table_name, privilege_type
                """,
                (role_name,),
            ).fetchall()
            grants = {(r["table_name"], r["privilege_type"]) for r in priv_rows}
            allowed = {
                ("outlook_forecasts", "INSERT"),
                ("outlook_forecasts", "SELECT"),
                ("outlook_outcomes", "INSERT"),
                ("outlook_outcomes", "SELECT"),
            }
            if grants == allowed:
                checks.append(
                    (
                        "2_restricted_role_privileges",
                        "VERIFIED",
                        (
                            f"db={active_db} ledger_conn={ledger_user} (!={owner_user}); "
                            "INSERT/SELECT only"
                        ),
                    )
                )
            else:
                checks.append(
                    ("2_restricted_role_privileges", "FAILED", f"Unexpected grants: {sorted(grants)}")
                )
        except (psycopg.Error, RuntimeError) as exc:
            checks.append(("2_restricted_role_privileges", "FAILED", str(exc)))

        if app_store is not None and app_conn is not None:
            admin_store = PostgresStore(admin_conn)
            now = datetime(2026, 11, 27, 15, 35, tzinfo=IST)
            target = datetime(2026, 11, 30, 15, 30, tzinfo=IST)
            admin_store.upsert_instruments(
                [
                    InstrumentRecord(
                        exchange="NSE",
                        tradingsymbol="NIFTY 50",
                        name="NIFTY 50",
                        instrument_token=256265,
                        exchange_token=None,
                        instrument_type="INDEX",
                        segment="INDICES",
                        tick_size=Decimal("0.05"),
                        lot_size=1,
                    )
                ]
            )
            inst = admin_store.get("NSE", "NIFTY 50")
            assert inst is not None

            gid = new_forecast_group_id()
            entries = [
                ForecastCreate(
                    forecast_group_id=gid,
                    instrument_id=inst.id,
                    exchange="NSE",
                    tradingsymbol="NIFTY 50",
                    horizon="next_session",
                    forecast_type="direction",
                    model_name="multinomial_logistic",
                    model_role="shadow",
                    decision_time=now,
                    target_time=target,
                    model_version="pg-smoke-v1",
                    feature_snapshot={"trend_num": 1.0},
                    feature_hash="pgsmoke",
                    feature_availability={"available": ["trend_num"], "unavailable": []},
                    prob_up=0.45,
                    prob_flat=0.30,
                    prob_down=0.25,
                    bias_label="CONTEXT_ONLY",
                    data_freshness="LIVE",
                    is_simulated=False,
                    shadow_mode=True,
                ),
                ForecastCreate(
                    forecast_group_id=gid,
                    instrument_id=inst.id,
                    exchange="NSE",
                    tradingsymbol="NIFTY 50",
                    horizon="next_session",
                    forecast_type="direction",
                    model_name="climatology",
                    model_role="baseline",
                    decision_time=now,
                    target_time=target,
                    model_version="clim-v1",
                    feature_snapshot={"train_n": 100},
                    feature_hash="pgsmoke",
                    feature_availability={},
                    prob_up=0.35,
                    prob_flat=0.35,
                    prob_down=0.30,
                    bias_label="UP",
                    data_freshness="LIVE",
                    is_simulated=False,
                    shadow_mode=True,
                ),
                ForecastCreate(
                    forecast_group_id=gid,
                    instrument_id=inst.id,
                    exchange="NSE",
                    tradingsymbol="NIFTY 50",
                    horizon="next_session",
                    forecast_type="direction",
                    model_name="smoothed_persistence",
                    model_role="baseline",
                    decision_time=now,
                    target_time=target,
                    model_version="persist-alpha-0.35",
                    feature_snapshot={"train_n": 100},
                    feature_hash="pgsmoke",
                    feature_availability={},
                    prob_up=0.70,
                    prob_flat=0.15,
                    prob_down=0.15,
                    bias_label="UP",
                    data_freshness="LIVE",
                    is_simulated=False,
                    shadow_mode=True,
                ),
            ]
            try:
                owner_rejected = False
                try:
                    append_forecast_bundle(admin_store, entries)
                except LedgerRequiresPostgresError:
                    owner_rejected = True
                ids = append_forecast_bundle(app_store, entries)
                if not owner_rejected:
                    checks.append(
                        (
                            "3_restricted_role_insert",
                            "FAILED",
                            "Owner-only PostgresStore was NOT rejected from ledger write",
                        )
                    )
                else:
                    checks.append(
                        (
                            "3_restricted_role_insert",
                            "VERIFIED",
                            (
                                f"Inserted {len(ids)} sibling rows as {role_name}; "
                                "owner-only rejected"
                            ),
                        )
                    )
            except (psycopg.Error, LedgerRequiresPostgresError) as exc:
                ids = []
                checks.append(("3_restricted_role_insert", "FAILED", str(exc)))

            try:
                admin_store.save_candles(
                    inst.id,
                    "1d",
                    [
                        Bar(
                            now.replace(hour=9, minute=15),
                            Decimal(25000),
                            Decimal(25100),
                            Decimal(24950),
                            Decimal(25050),
                            Decimal(1000),
                            False,
                            source="kite",
                        ),
                        Bar(
                            target.replace(hour=9, minute=15),
                            Decimal(25060),
                            Decimal(25220),
                            Decimal(25010),
                            Decimal(25200),
                            Decimal(1100),
                            False,
                            source="kite",
                        ),
                    ],
                )
                resolved = resolve_due_forecasts(app_store, now=target + timedelta(minutes=5))
                pairs, _ = list_resolved_pairs(
                    app_store, exchange="NSE", tradingsymbol="NIFTY 50", horizon="next_session"
                )
                sc = load_scorecard(
                    app_store, exchange="NSE", tradingsymbol="NIFTY 50", horizon="next_session"
                )
                assert resolved["resolved"] >= 3, (
                    f"Expected >= 3 resolved forecasts, got {resolved}"
                )
                assert len(pairs) >= 3, f"Expected >= 3 resolved pairs, got {len(pairs)}"
                assert sc.resolved_n >= 1, f"Expected scorecard resolved_n >= 1, got {sc}"
                checks_8 = (
                    "8_resolver_and_scorecard",
                    "VERIFIED",
                    f"resolved={resolved}, pairs={len(pairs)}, scorecard_n={sc.resolved_n}",
                )
            except (psycopg.Error, AssertionError) as exc:
                checks_8 = ("8_resolver_and_scorecard", "FAILED", str(exc))

            row_id = ids[0] if ids else 1
            for check_key, conn_obj, stmts in (
                (
                    "4_app_update_blocked",
                    app_conn,
                    (
                        f"UPDATE outlook_forecasts SET bias_label = 'UP' WHERE id = {row_id}",
                        (
                            f"UPDATE outlook_outcomes SET realised_class = 'DOWN' "
                            f"WHERE forecast_id = {row_id}"
                        ),
                    ),
                ),
                (
                    "5_app_delete_blocked",
                    app_conn,
                    (
                        f"DELETE FROM outlook_forecasts WHERE id = {row_id}",
                        f"DELETE FROM outlook_outcomes WHERE forecast_id = {row_id}",
                    ),
                ),
                (
                    "6_app_truncate_blocked",
                    app_conn,
                    ("TRUNCATE TABLE outlook_forecasts", "TRUNCATE TABLE outlook_outcomes"),
                ),
                (
                    "7_owner_truncate_blocked",
                    admin_conn,
                    ("TRUNCATE TABLE outlook_forecasts", "TRUNCATE TABLE outlook_outcomes"),
                ),
            ):
                blocked: list[str] = []
                failed_sql: str | None = None
                for stmt in stmts:
                    try:
                        conn_obj.execute(stmt)
                        failed_sql = stmt
                        break
                    except psycopg.Error as exc:
                        blocked.append(type(exc).__name__)
                if failed_sql is not None:
                    checks.append((check_key, "FAILED", f"Succeeded unexpectedly: {failed_sql}"))
                else:
                    checks.append(
                        (check_key, "VERIFIED", f"Blocked both tables ({', '.join(blocked)})")
                    )

            checks.append(checks_8)
    finally:
        if app_store is not None:
            app_store.close()
        if admin_conn is not None and (
            app_store is None or admin_conn is not getattr(app_store, "conn", None)
        ):
            admin_conn.close()
        try:
            _drop_throwaway_db(control_conn, VERIFY_DB_NAME)
            print(f"cleanup: dropped throwaway database {VERIFY_DB_NAME}")
        finally:
            control_conn.close()

    any_failed = len(checks) < 8 or any(status != "VERIFIED" for _, status, _ in checks)
    for key, status, detail in checks:
        print(f"{status} [{key}]: {detail}")
    return 1 if any_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
