"""PostgreSQL backup and throwaway-restore script without printing connection strings.

Uses `pg_dump` / `pg_restore` against the local PostgreSQL binary path (auto-detecting
PostgreSQL 16 or newer on PATH or under Program Files), stores dumps in the gitignored
`backups/` folder, and verifies round-trip integrity in a throwaway database.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import Settings

_EXPECTED_LEDGER_TRIGGERS = {
    ("outlook_forecasts", "outlook_forecasts_immutable"),
    ("outlook_forecasts", "outlook_forecasts_no_truncate"),
    ("outlook_outcomes", "outlook_outcomes_no_truncate"),
}


def _find_pg_tool(tool_name: str) -> Path | None:
    on_path = shutil.which(tool_name)
    if on_path:
        return Path(on_path)
    exe_name = f"{tool_name}.exe" if os.name == "nt" else tool_name
    for base in (Path(r"C:\Program Files\PostgreSQL"), Path("/usr/lib/postgresql")):
        if not base.exists():
            continue
        candidates = sorted(base.glob(f"*/bin/{exe_name}"), reverse=True)
        if candidates:
            return candidates[0]
    return None


def _parse_db_parts(dsn: str) -> dict[str, str]:
    parsed = urlparse(dsn)
    host = parsed.hostname or "127.0.0.1"
    if host == "localhost":
        host = "127.0.0.1"
    port = str(parsed.port or 5432)
    user = unquote(parsed.username) if parsed.username else "trader"
    password = unquote(parsed.password) if parsed.password else ""
    dbname = parsed.path.lstrip("/") or "market"
    return {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "dbname": dbname,
    }


def _safe_err(text: str, secret: str) -> str:
    cleaned = text.strip()
    if secret:
        cleaned = cleaned.replace(secret, "***")
    return cleaned.splitlines()[0] if cleaned else "command failed"


def _run_pg_cli(cmd: list[str], *, password: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if password:
        env["PGPASSWORD"] = password
    return subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _create_throwaway_db(parts: dict[str, str], target_db: str) -> None:
    import psycopg
    from psycopg import sql

    with (
        psycopg.connect(
            host=parts["host"],
            port=int(parts["port"]),
            dbname="postgres",
            user=parts["user"],
            password=parts["password"],
            autocommit=True,
            connect_timeout=5,
        ) as conn,
        conn.cursor() as cur,
    ):
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (target_db,),
        )
        cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(target_db)))
        cur.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(target_db),
                sql.Identifier(parts["user"]),
            )
        )


def _drop_throwaway_db(parts: dict[str, str], target_db: str) -> None:
    import psycopg
    from psycopg import sql

    with (
        psycopg.connect(
            host=parts["host"],
            port=int(parts["port"]),
            dbname="postgres",
            user=parts["user"],
            password=parts["password"],
            autocommit=True,
            connect_timeout=5,
        ) as conn,
        conn.cursor() as cur,
    ):
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (target_db,),
        )
        cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(target_db)))


def _create_backup(
    parts: dict[str, str],
    output_dir: Path,
    filename: str | None = None,
) -> Path:
    pg_dump = _find_pg_tool("pg_dump")
    if pg_dump is None:
        raise RuntimeError("pg_dump binary not found on PATH or PostgreSQL install directory.")
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_file = output_dir / (filename or f"{parts['dbname']}_{stamp}.dump")
    proc = _run_pg_cli(
        [
            str(pg_dump),
            "--format=custom",
            "--no-owner",
            "--no-privileges",
            "--host",
            parts["host"],
            "--port",
            parts["port"],
            "--username",
            parts["user"],
            "--file",
            str(out_file),
            parts["dbname"],
        ],
        password=parts["password"],
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pg_dump failed: {_safe_err(proc.stderr, parts['password'])}")
    return out_file


def _restore_backup(
    parts: dict[str, str],
    dump_file: Path,
    target_db: str,
) -> None:
    pg_restore = _find_pg_tool("pg_restore")
    if pg_restore is None:
        raise RuntimeError("pg_restore binary not found on PATH or PostgreSQL install directory.")
    if not dump_file.exists():
        raise FileNotFoundError(f"Backup archive not found: {dump_file.name}")
    proc = _run_pg_cli(
        [
            str(pg_restore),
            "--no-owner",
            "--no-privileges",
            "--host",
            parts["host"],
            "--port",
            parts["port"],
            "--username",
            parts["user"],
            "--dbname",
            target_db,
            str(dump_file),
        ],
        password=parts["password"],
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pg_restore failed: {_safe_err(proc.stderr, parts['password'])}")


def _inspect_db_integrity(parts: dict[str, str], dbname: str) -> dict[str, object]:
    import psycopg

    with (
        psycopg.connect(
            host=parts["host"],
            port=int(parts["port"]),
            dbname=dbname,
            user=parts["user"],
            password=parts["password"],
            connect_timeout=5,
        ) as conn,
        conn.cursor() as cur,
    ):
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' ORDER BY table_name"
        )
        tables = [r[0] for r in cur.fetchall()]
        cur.execute("SELECT COUNT(*) FROM outlook_forecasts")
        fc = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM outlook_outcomes")
        oc = cur.fetchone()[0]
        cur.execute(
            """
            SELECT c.relname, t.tgname
            FROM pg_trigger t
            JOIN pg_class c ON c.oid = t.tgrelid
            WHERE NOT t.tgisinternal
              AND c.relname IN ('outlook_forecasts', 'outlook_outcomes')
            """
        )
        triggers = {(r[0], r[1]) for r in cur.fetchall()}
    return {
        "tables": tables,
        "outlook_forecasts": fc,
        "outlook_outcomes": oc,
        "triggers": triggers,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Backup and verify restore of the local PostgreSQL market database."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_bak = sub.add_parser("backup", help="Create a pg_dump custom-format archive in backups/.")
    p_bak.add_argument("--output-dir", default=str(ROOT / "backups"))
    p_bak.add_argument("--filename", default=None)

    p_res = sub.add_parser("restore", help="Restore an archive into a target database.")
    p_res.add_argument("--file", required=True)
    p_res.add_argument("--target-db", required=True)
    p_res.add_argument(
        "--allow-live",
        action="store_true",
        help="Required if --target-db matches the configured live database name.",
    )

    p_ver = sub.add_parser(
        "verify",
        help="Dump source DB, restore into a throwaway DB, verify schema & triggers, then drop it.",
    )
    p_ver.add_argument("--output-dir", default=str(ROOT / "backups"))
    p_ver.add_argument("--throwaway-db", default="market_backup_verify")
    p_ver.add_argument("--keep-dump", action="store_true")

    args = parser.parse_args()
    settings = Settings()
    parts = _parse_db_parts(settings.database_url)

    try:
        if args.command == "backup":
            dump_path = _create_backup(parts, Path(args.output_dir), args.filename)
            print(f"VERIFIED [backup]: file=backups/{dump_path.name} bytes={dump_path.stat().st_size}")
            return 0

        if args.command == "restore":
            if args.target_db == parts["dbname"] and not args.allow_live:
                print(
                    "FAILED [restore]: Refusing to overwrite live database without --allow-live."
                )
                return 1
            _create_throwaway_db(parts, args.target_db)
            _restore_backup(parts, Path(args.file), args.target_db)
            print(f"VERIFIED [restore]: target_db={args.target_db} file={Path(args.file).name}")
            return 0

        # verify command
        if args.throwaway_db == parts["dbname"]:
            print("FAILED [verify]: throwaway DB name must differ from configured live database.")
            return 1

        src = _inspect_db_integrity(parts, parts["dbname"])
        dump_path = _create_backup(parts, Path(args.output_dir))
        print(
            f"VERIFIED [backup_dump]: file=backups/{dump_path.name} "
            f"bytes={dump_path.stat().st_size}"
        )
        try:
            _create_throwaway_db(parts, args.throwaway_db)
            _restore_backup(parts, dump_path, args.throwaway_db)
            restored = _inspect_db_integrity(parts, args.throwaway_db)

            if restored["tables"] != src["tables"] or len(restored["tables"]) == 0:
                print(
                    f"FAILED [verify_tables]: src={len(src['tables'])} "
                    f"restored={len(restored['tables'])}"
                )
                return 1
            if (
                restored["outlook_forecasts"] != src["outlook_forecasts"]
                or restored["outlook_outcomes"] != src["outlook_outcomes"]
            ):
                print("FAILED [verify_counts]: ledger row counts differ after restore")
                return 1
            if not _EXPECTED_LEDGER_TRIGGERS.issubset(restored["triggers"]):
                missing = _EXPECTED_LEDGER_TRIGGERS - restored["triggers"]
                print(f"FAILED [verify_triggers]: missing={sorted(missing)}")
                return 1

            print(
                f"VERIFIED [throwaway_restore]: db={args.throwaway_db} "
                f"tables={len(restored['tables'])} "
                f"outlook_forecasts={restored['outlook_forecasts']} "
                f"outlook_outcomes={restored['outlook_outcomes']} "
                f"ledger_triggers={len(_EXPECTED_LEDGER_TRIGGERS)}"
            )
            return 0
        finally:
            try:
                _drop_throwaway_db(parts, args.throwaway_db)
                print(f"cleanup: dropped throwaway database {args.throwaway_db}")
            except OSError as exc:
                print(f"cleanup warning: {type(exc).__name__}")
            if not args.keep_dump and dump_path.exists():
                dump_path.unlink(missing_ok=True)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"FAILED [{args.command}]: {_safe_err(str(exc), parts['password'])}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
