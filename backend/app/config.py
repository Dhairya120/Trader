"""Process settings. Secrets stay here and never go to the frontend."""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    tz: str = "Asia/Kolkata"
    data_provider: str = "kite"
    app_secret: str = ""

    kite_api_key: str = ""
    kite_api_secret: str = ""
    kite_redirect_url: str = "http://127.0.0.1:5000/callback"
    kite_token_file: str = ".kite_token.json"

    groww_api_key: str = ""
    groww_api_secret: str = ""
    groww_access_token: str = ""

    database_url: str = "postgresql://trader@localhost:5432/market"
    outlook_ledger_role: str = "outlook_writer"
    outlook_app_password: str = ""
    outlook_ledger_database_url: str = ""
    redis_url: str = "redis://localhost:6379/0"

    stale_index_seconds: int = 5
    stale_equity_seconds: int = 15
    unavailable_seconds: int = 30

    news_stale_hours: int = 24
    gemini_api_key: str = ""
    gemini_model: str = ""
    groq_api_key: str = ""
    groq_model: str = ""
    llm_provider: str = ""
    llm_model: str = ""
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_config_file: str = str(ROOT / "config" / "llm.yaml")
    llm_per_run_cap: int = 0

    frontend_origin: str = "http://127.0.0.1:3000"
    cors_origins: str = ""

    @property
    def allowed_origins(self) -> list[str]:
        """Return explicit allowed browser origins without allowing wildcard '*'."""
        candidates = [
            self.frontend_origin.strip(),
            "http://127.0.0.1:3000",
            "http://localhost:3000",
            "http://[::1]:3000",
            *(item.strip() for item in self.cors_origins.split(",") if item.strip()),
        ]
        seen: list[str] = []
        for origin in candidates:
            if origin and origin != "*" and origin not in seen:
                seen.append(origin)
        return seen

    @property
    def holidays_path(self) -> Path:
        return ROOT / "config" / "market_holidays.yaml"

    @property
    def news_feeds_path(self) -> Path:
        return ROOT / "config" / "news_feeds.yaml"

    @property
    def costs_path(self) -> Path:
        return ROOT / "config" / "costs.yaml"

    @property
    def outlook_config_path(self) -> Path:
        return ROOT / "config" / "outlook.yaml"

    @property
    def events_config_path(self) -> Path:
        return ROOT / "config" / "events.yaml"

    @property
    def llm_config_path(self) -> Path:
        if self.llm_config_file:
            return Path(self.llm_config_file)
        return ROOT / "config" / "llm.yaml"
