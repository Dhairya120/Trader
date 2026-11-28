"""Persistence. Postgres when Timescale is up; memory when it is not."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from ingest.candles import Bar
from providers.base import InstrumentRecord, QuoteRecord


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


class PostgresStore(MemoryStore):
    """Same calls as memory, with Phase 1 tables persisted to TimescaleDB."""

    kind = "postgres"

    def __init__(self, conn) -> None:
        self.conn = conn
        super().__init__()
        self._reload_ids()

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
            )
            for bar in bars
        ]
        with self.conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO candles (
                  instrument_id, timeframe, open_time, open, high, low, close,
                  volume, is_gap, has_gap, source, reconciled_at
                )
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (instrument_id, timeframe, open_time) DO UPDATE SET
                  open = EXCLUDED.open,
                  high = EXCLUDED.high,
                  low = EXCLUDED.low,
                  close = EXCLUDED.close,
                  volume = EXCLUDED.volume,
                  is_gap = EXCLUDED.is_gap,
                  has_gap = EXCLUDED.has_gap,
                  source = EXCLUDED.source,
                  reconciled_at = COALESCE(EXCLUDED.reconciled_at, candles.reconciled_at)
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
            "SELECT open_time, open, high, low, close, volume, is_gap, has_gap, source "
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
