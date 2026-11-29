"""Load and validate research daily CSV files from data/research/."""

from __future__ import annotations

import csv
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import yaml
from ingest.candles import Bar
from market.session import IST


@dataclass(frozen=True)
class DatasetMetadata:
    filename: str
    source_url: str
    download_date: str


@dataclass(frozen=True)
class LoadResult:
    instrument: str
    bars: list[Bar]
    row_count: int
    date_range: tuple[date, date]
    unexpected_weekday_gaps: list[date]
    holiday_gaps_count: int
    metadata: DatasetMetadata | None
    warnings: list[str]
    errors: list[str]


class DataValidationError(Exception):
    pass


_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_DIR = _REPO_ROOT / "data" / "research"
_DEFAULT_HOLIDAYS_FILE = _REPO_ROOT / "config" / "nse_holidays_historical.yaml"

FILE_MAP: dict[str, str] = {
    "NIFTY 50": "NIFTY_50_daily.csv",
    "NIFTY BANK": "NIFTY_BANK_daily.csv",
    "INDIA VIX": "INDIA_VIX_daily.csv",
    "SENSEX": "SENSEX_daily.csv",
}


def load_historical_nse_holidays(
    holidays_file: Path | None = None,
) -> set[date]:
    """Load official historical NSE weekday holidays from YAML."""
    path = holidays_file or _DEFAULT_HOLIDAYS_FILE
    if not path.exists():
        raise DataValidationError(f"Holidays reference file not found: {path}")

    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    holidays: set[date] = set()
    for item in raw.get("weekday_holidays", []):
        dt_val = item["date"]
        if isinstance(dt_val, date):
            holidays.add(dt_val)
        else:
            holidays.add(datetime.strptime(str(dt_val), "%Y-%m-%d").date())
    return holidays


def load_research_metadata(
    directory: Path,
    filename: str,
    *,
    require_metadata: bool = False,
) -> DatasetMetadata | None:
    """Validate and return metadata.yaml entry for a research CSV if present."""
    meta_path = directory / "metadata.yaml"
    if not meta_path.exists():
        if require_metadata:
            raise DataValidationError(f"metadata.yaml not found in {directory}")
        return None

    raw = yaml.safe_load(meta_path.read_text(encoding="utf-8")) or {}
    entry = (raw.get("files") or {}).get(filename)
    if not entry:
        raise DataValidationError(
            f"Missing metadata.yaml entry for {filename}"
        )
    source_url = str(entry.get("source_url") or "").strip()
    download_date = str(entry.get("download_date") or "").strip()
    if not source_url or not download_date:
        raise DataValidationError(
            f"Incomplete metadata.yaml for {filename}: "
            "source_url and download_date required"
        )
    return DatasetMetadata(
        filename=filename,
        source_url=source_url,
        download_date=download_date,
    )


def load_research_csv(
    instrument: str,
    *,
    data_dir: Path | None = None,
    holidays: AbstractSet[date] | None = None,
    strict_holidays: bool = True,
    require_metadata: bool = True,
    vix_low: float = 5.0,
    vix_high: float = 90.0,
) -> LoadResult:
    """Load a daily CSV, validate strictly, and return Bar objects.

    Validation rules:
    - metadata.yaml present with source_url & download_date (when require_metadata=True)
    - Dates strictly ascending with no duplicates
    - Open, High, Low, Close strictly > 0
    - Low <= min(Open, Close) <= max(Open, Close) <= High
    - India VIX Close in [vix_low, vix_high]
    - Missing weekdays between first_date and last_date must be official NSE
      exchange holidays (raises DataValidationError if strict_holidays=True)
    """
    directory = data_dir or _DEFAULT_DIR
    filename = FILE_MAP.get(instrument)
    if filename is None:
        raise DataValidationError(
            f"Unknown instrument: {instrument!r}. "
            f"Known: {list(FILE_MAP.keys())}"
        )

    filepath = directory / filename
    if not filepath.exists():
        raise DataValidationError(f"File not found: {filepath}")

    metadata = load_research_metadata(
        directory,
        filename,
        require_metadata=require_metadata,
    )
    holiday_set = (
        set(holidays)
        if holidays is not None
        else load_historical_nse_holidays()
    )

    bars: list[Bar] = []
    seen_dates: set[date] = set()
    warnings: list[str] = []
    errors: list[str] = []
    prev_date: date | None = None
    is_vix = instrument == "INDIA VIX"

    with open(filepath, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        required = {"Date", "Open", "High", "Low", "Close"}
        if not required.issubset(set(reader.fieldnames or [])):
            raise DataValidationError(
                f"Missing columns in {filename}: "
                f"need {required}, got {reader.fieldnames}"
            )

        for line_num, row in enumerate(reader, start=2):
            try:
                dt = datetime.strptime(row["Date"], "%Y-%m-%d").date()
            except ValueError:
                errors.append(
                    f"Line {line_num}: invalid date {row['Date']!r}"
                )
                continue

            if prev_date is not None and dt <= prev_date:
                errors.append(
                    f"Line {line_num}: date {dt} is not strictly after "
                    f"previous {prev_date}"
                )
                continue

            try:
                o = float(row["Open"])
                h = float(row["High"])
                lo_val = float(row["Low"])
                c = float(row["Close"])
            except (ValueError, TypeError):
                errors.append(
                    f"Line {line_num}: non-numeric OHLC on {dt}"
                )
                continue

            if o <= 0 or h <= 0 or lo_val <= 0 or c <= 0:
                errors.append(
                    f"Line {line_num}: non-positive OHLC on {dt}"
                )
                continue

            min_oc = min(o, c)
            max_oc = max(o, c)
            if lo_val > min_oc or max_oc > h:
                errors.append(
                    f"Line {line_num}: impossible OHLC on {dt} "
                    f"(O={o}, H={h}, L={lo_val}, C={c})"
                )
                continue

            if is_vix and not (vix_low <= c <= vix_high):
                errors.append(
                    f"Line {line_num}: VIX close {c} outside "
                    f"[{vix_low}, {vix_high}] on {dt}"
                )
                continue

            vol_str = row.get("Volume", "").strip()
            vol = (
                Decimal(vol_str)
                if vol_str and vol_str != ""
                else None
            )

            open_time = datetime(
                dt.year, dt.month, dt.day, 9, 15, tzinfo=IST
            )
            bar = Bar(
                open_time=open_time,
                open=Decimal(str(round(o, 2))),
                high=Decimal(str(round(h, 2))),
                low=Decimal(str(round(lo_val, 2))),
                close=Decimal(str(round(c, 2))),
                volume=vol,
                is_gap=False,
                source="yahoo_research",
            )
            bars.append(bar)
            seen_dates.add(dt)
            prev_date = dt

    if not bars:
        raise DataValidationError(
            f"No valid rows in {filename}. Errors: {errors}"
        )

    if errors:
        raise DataValidationError(
            f"{len(errors)} validation errors in {filename}: "
            + "; ".join(errors[:10])
        )

    first_day = bars[0].open_time.date()
    last_day = bars[-1].open_time.date()

    # Check weekday gaps between first_day and last_day against official exchange holidays
    holiday_gaps = 0
    unexpected_gaps: list[date] = []
    cur = first_day
    while cur <= last_day:
        if cur.weekday() < 5 and cur not in seen_dates:
            if cur in holiday_set:
                holiday_gaps += 1
            else:
                unexpected_gaps.append(cur)
        cur += timedelta(days=1)

    if unexpected_gaps:
        gap_list = ", ".join(d.isoformat() for d in unexpected_gaps[:10])
        msg = (
            f"{len(unexpected_gaps)} non-holiday weekday gaps in {filename}: "
            f"{gap_list}"
        )
        if strict_holidays:
            raise DataValidationError(msg)
        warnings.append(msg)

    return LoadResult(
        instrument=instrument,
        bars=bars,
        row_count=len(bars),
        date_range=(first_day, last_day),
        unexpected_weekday_gaps=unexpected_gaps,
        holiday_gaps_count=holiday_gaps,
        metadata=metadata,
        warnings=warnings,
        errors=errors,
    )


def load_vix_by_date(
    *,
    data_dir: Path | None = None,
    strict_holidays: bool = False,
    require_metadata: bool = True,
) -> dict[date, float]:
    """Load India VIX daily closes as a {date: close} mapping (never imputed)."""
    result = load_research_csv(
        "INDIA VIX",
        data_dir=data_dir,
        strict_holidays=strict_holidays,
        require_metadata=require_metadata,
    )
    return {
        bar.open_time.date(): float(bar.close)
        for bar in result.bars
    }
