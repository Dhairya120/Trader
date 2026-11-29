"""Idempotent local PostgreSQL 16 or newer (tested on 19) bootstrap for the Market Outlook append-only ledger.

Creates owner role `trader` (LOGIN CREATEROLE) and database `market`, generates
distinct 32-character alphanumeric passwords via `secrets`, and updates `.env`
in place without printing any secrets or creating backup files.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import secrets
import socket
import string
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
_ALNUM = string.ascii_letters + string.digits
_ENV_LINE_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")
_ROLE_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_PLACEHOLDER_MARKERS = ("change_me", "CHANGE_BEFORE_STARTING_POSTGRES")


def _generate_alnum_password(length: int = 32) -> str:
    return "".join(secrets.choice(_ALNUM) for _ in range(length))


def _check_port(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _strip_quotes(val: str) -> str:
    clean = val.strip()
    if len(clean) >= 2 and clean[0] == clean[-1] and clean[0] in {"'", '"'}:
        return clean[1:-1]
    return clean


def _is_set_secret_value(key: str, raw_val: str | None) -> bool:
    if raw_val is None:
        return False
    val = _strip_quotes(raw_val)
    if not val:
        return False
    if any(marker in val for marker in _PLACEHOLDER_MARKERS):
        return False
    if key in {"DATABASE_URL", "OUTLOOK_LEDGER_DATABASE_URL"}:
        parsed = urlparse(val)
        return bool(parsed.scheme and parsed.username and parsed.password and parsed.hostname)
    return True


def _extract_url_password(raw_val: str | None) -> str | None:
    if not raw_val:
        return None
    val = _strip_quotes(raw_val)
    parsed = urlparse(val)
    pw = parsed.password
    if not pw or any(marker in pw for marker in _PLACEHOLDER_MARKERS):
        return None
    return pw


def _parse_env_lines(env_path: Path) -> tuple[list[str], dict[str, tuple[int, str]]]:
    if not env_path.exists():
        return [], {}
    lines = env_path.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    index: dict[str, tuple[int, str]] = {}
    for idx, line in enumerate(lines):
        match = _ENV_LINE_RE.match(line.rstrip("\r\n"))
        if match:
            index[match.group(1)] = (idx, match.group(2))
    return lines, index


def _update_env_in_place(
    env_path: Path,
    updates: dict[str, str],
    *,
    rotate: bool,
) -> int:
    lines, index = _parse_env_lines(env_path)
    newline = "\r\n" if any(line.endswith("\r\n") for line in lines) else "\n"
    written = 0

    for key, new_val in updates.items():
        if key in index:
            idx, existing_raw = index[key]
            if not rotate and _is_set_secret_value(key, existing_raw):
                continue
            line_ending = (
                "\r\n"
                if lines[idx].endswith("\r\n")
                else ("\n" if lines[idx].endswith("\n") else newline)
            )
            lines[idx] = f"{key}={new_val}{line_ending}"
            written += 1
        else:
            if lines and not lines[-1].endswith(("\n", "\r\n")):
                lines[-1] = lines[-1] + newline
            lines.append(f"{key}={new_val}{newline}")
            index[key] = (len(lines) - 1, new_val)
            written += 1

    env_path.write_text("".join(lines), encoding="utf-8")
    return written


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Provision local PostgreSQL 16 or newer (tested on 19) role/db and .env ledger settings."
    )
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument(
        "--rotate",
        action="store_true",
        help="Rotate passwords and overwrite already-set DB keys in .env",
    )
    args = parser.parse_args()

    connect_host = "127.0.0.1" if args.host == "localhost" else args.host
    if not _check_port(connect_host, args.port):
        print(
            f"FAILED [connect]: PostgreSQL is not reachable on {args.host}:{args.port}. "
            'The PostgreSQL service may be stopped, so start "postgresql-x64-19" '
            '(or "postgresql-x64-16") in Windows Services and try again.'
        )
        return 1

    try:
        import psycopg
        from psycopg import sql
    except ImportError:
        print("FAILED [driver]: psycopg is not installed in this Python environment.")
        return 1

    pg_password = os.environ.pop("PG_SUPERUSER_PASSWORD", "")
    if not pg_password:
        try:
            if sys.stdin is not None and sys.stdin.isatty():
                pg_password = getpass.getpass(
                    "PostgreSQL superuser (postgres) password (hidden; press Enter): "
                )
            else:
                pg_password = sys.stdin.readline().rstrip("\r\n")
        except KeyboardInterrupt:
            print("\nABORTED: cancelled password prompt.")
            return 1
    if not pg_password:
        print("FAILED [input]: Empty postgres password provided.")
        return 1

    try:
        admin_conn = psycopg.connect(
            host=connect_host,
            port=args.port,
            dbname="postgres",
            user="postgres",
            password=pg_password,
            autocommit=True,
            connect_timeout=5,
        )
    except psycopg.Error as exc:
        err_line = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        err_line = err_line.replace(pg_password, "***")
        print(f"FAILED [auth]: Could not connect as postgres ({type(exc).__name__}: {err_line}).")
        return 1

    env_path = Path(args.env_file)
    _, env_index = _parse_env_lines(env_path)

    existing_role_raw = env_index.get("OUTLOOK_LEDGER_ROLE", (0, ""))[1]
    existing_role = _strip_quotes(existing_role_raw)
    ledger_role = existing_role if _ROLE_IDENT_RE.match(existing_role) else "outlook_writer"

    raw_pg_pw = env_index.get("POSTGRES_PASSWORD", (0, ""))[1]
    fallback_owner_pw = (
        _strip_quotes(raw_pg_pw)
        if _is_set_secret_value("POSTGRES_PASSWORD", raw_pg_pw)
        else None
    )
    existing_owner_pw = (
        _extract_url_password(env_index.get("DATABASE_URL", (0, ""))[1]) or fallback_owner_pw
    )
    if args.rotate or not existing_owner_pw:
        owner_pw = _generate_alnum_password(32)
    else:
        owner_pw = existing_owner_pw

    existing_writer_pw = None
    raw_app_pw = _strip_quotes(env_index.get("OUTLOOK_APP_PASSWORD", (0, ""))[1])
    if raw_app_pw and not any(m in raw_app_pw for m in _PLACEHOLDER_MARKERS):
        existing_writer_pw = raw_app_pw
    if existing_writer_pw is None:
        existing_writer_pw = _extract_url_password(
            env_index.get("OUTLOOK_LEDGER_DATABASE_URL", (0, ""))[1]
        )
    if args.rotate or not existing_writer_pw or existing_writer_pw == owner_pw:
        writer_pw = _generate_alnum_password(32)
        while writer_pw == owner_pw:
            writer_pw = _generate_alnum_password(32)
    else:
        writer_pw = existing_writer_pw

    try:
        with admin_conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", ("trader",))
            trader_exists = cur.fetchone() is not None
            if not trader_exists:
                cur.execute(
                    sql.SQL("CREATE ROLE {} WITH LOGIN CREATEDB CREATEROLE PASSWORD {}").format(
                        sql.Identifier("trader"),
                        sql.Literal(owner_pw),
                    )
                )
                print("role trader: created")
            else:
                if args.rotate:
                    cur.execute(
                        sql.SQL(
                            "ALTER ROLE {} WITH LOGIN CREATEDB CREATEROLE PASSWORD {}"
                        ).format(
                            sql.Identifier("trader"),
                            sql.Literal(owner_pw),
                        )
                    )
                    print("role trader: reused (password rotated)")
                else:
                    cur.execute(
                        sql.SQL("ALTER ROLE {} WITH LOGIN CREATEDB CREATEROLE").format(
                            sql.Identifier("trader")
                        )
                    )
                    print("role trader: exists (reused)")

            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", ("market",))
            db_exists = cur.fetchone() is not None
            if not db_exists:
                cur.execute(
                    sql.SQL("CREATE DATABASE {} OWNER {}").format(
                        sql.Identifier("market"),
                        sql.Identifier("trader"),
                    )
                )
                print("database market: created")
            else:
                cur.execute(
                    sql.SQL("ALTER DATABASE {} OWNER TO {}").format(
                        sql.Identifier("market"),
                        sql.Identifier("trader"),
                    )
                )
                print("database market: exists (reused)")

            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ledger_role,))
            if cur.fetchone() is not None:
                cur.execute(
                    sql.SQL("GRANT {} TO {} WITH ADMIN OPTION").format(
                        sql.Identifier(ledger_role),
                        sql.Identifier("trader"),
                    )
                )
    except psycopg.Error as exc:
        print(f"FAILED [postgres]: Database setup error ({type(exc).__name__}).")
        return 1
    finally:
        admin_conn.close()

    updates = {
        "POSTGRES_PASSWORD": owner_pw,
        "DATABASE_URL": f"postgresql://trader:{owner_pw}@{args.host}:{args.port}/market",
        "OUTLOOK_LEDGER_ROLE": ledger_role,
        "OUTLOOK_APP_PASSWORD": writer_pw,
        "OUTLOOK_LEDGER_DATABASE_URL": (
            f"postgresql://{ledger_role}:{writer_pw}@{args.host}:{args.port}/market"
        ),
    }
    written = _update_env_in_place(env_path, updates, rotate=args.rotate)
    print(f".env: {written} keys written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
