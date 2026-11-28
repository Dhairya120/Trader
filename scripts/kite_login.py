"""
Kite Connect daily login helper.

Kite access tokens expire at 6 AM IST the next day, so run this once per
trading day. It opens the Kite login page, captures the one-time
request_token from the redirect, exchanges it for an access token, and saves
it to a local file (gitignored).

Setup:
    pip install kiteconnect python-dotenv
    cp .env.example .env        # then fill KITE_API_KEY / KITE_API_SECRET
    python scripts/kite_login.py

The redirect URL registered in the Kite developer console must match
KITE_REDIRECT_URL exactly (default: http://127.0.0.1:5000/callback).
"""
from __future__ import annotations

import json
import os
import sys
import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from kiteconnect import KiteConnect

load_dotenv()

IST = ZoneInfo("Asia/Kolkata")
API_KEY = os.getenv("KITE_API_KEY", "")
API_SECRET = os.getenv("KITE_API_SECRET", "")
REDIRECT_URL = os.getenv("KITE_REDIRECT_URL", "http://127.0.0.1:5000/callback")
TOKEN_FILE = os.getenv("KITE_TOKEN_FILE", ".kite_token.json")

_captured: dict[str, str] = {}


class _CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        parsed = urlparse(self.path)
        if parsed.path != urlparse(REDIRECT_URL).path:
            self.send_response(404)
            self.end_headers()
            return
        params = parse_qs(parsed.query)
        status = params.get("status", [""])[0]
        token = params.get("request_token", [""])[0]
        if status == "success" and token:
            _captured["request_token"] = token
            body = "Login successful. You can close this tab and return to the terminal."
            self.send_response(200)
        else:
            body = f"Login failed or cancelled (status={status!r}). Check the terminal."
            self.send_response(400)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *_args) -> None:  # silence request logging
        return


def _next_6am_ist(now: datetime) -> datetime:
    expiry = now.replace(hour=6, minute=0, second=0, microsecond=0)
    if expiry <= now:
        expiry += timedelta(days=1)
    return expiry


def main() -> int:
    if not API_KEY or not API_SECRET:
        print("Missing KITE_API_KEY / KITE_API_SECRET. Fill them in .env first.")
        return 1

    kite = KiteConnect(api_key=API_KEY)
    redirect = urlparse(REDIRECT_URL)
    host, port = redirect.hostname or "127.0.0.1", redirect.port or 80

    server = HTTPServer((host, port), _CallbackHandler)
    login_url = kite.login_url()
    print("Opening the Kite login page. If it does not open, visit:\n", login_url)
    webbrowser.open(login_url)

    print(f"Waiting for the redirect on {REDIRECT_URL} ...")
    # Handles one request at a time (e.g. favicon requests are ignored) until
    # the redirect carrying a valid request_token arrives. Ctrl+C to abort.
    while "request_token" not in _captured:
        server.handle_request()
    server.server_close()

    session = kite.generate_session(_captured["request_token"], api_secret=API_SECRET)
    now = datetime.now(IST)
    payload = {
        "access_token": session["access_token"],
        "user_id": session.get("user_id"),
        "created_at": now.isoformat(),
        "expires_at": _next_6am_ist(now).isoformat(),
    }
    with open(TOKEN_FILE, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass  # not supported on some platforms (e.g. Windows)

    print(f"Saved access token to {TOKEN_FILE} (valid until {payload['expires_at']}).")
    print("Never commit this file or share the token.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
