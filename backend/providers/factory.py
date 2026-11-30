"""Choose the provider. Simulated is refused outside development."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from app.config import Settings

from providers.groww.provider import GrowwProvider
from providers.kite.provider import KiteProvider
from providers.simulated.provider import SimulatedProvider


def build_provider(
    settings: Settings,
    access_token: str | None = None,
    expires_at: datetime | None = None,
    on_session_invalid: Callable[[], None] | None = None,
) -> KiteProvider | GrowwProvider | SimulatedProvider:
    if settings.data_provider == "simulated":
        if settings.app_env != "development":
            raise RuntimeError(
                "SimulatedProvider is unreachable when APP_ENV is not development"
            )
        return SimulatedProvider()
    if settings.data_provider == "groww":
        token = access_token or (settings.groww_access_token or None)
        return GrowwProvider(
            api_key=settings.groww_api_key,
            api_secret=settings.groww_api_secret,
            access_token=token,
            expires_at=expires_at,
            on_session_invalid=on_session_invalid,
        )
    if settings.data_provider != "kite":
        raise RuntimeError(f"Unknown DATA_PROVIDER {settings.data_provider}")
    return KiteProvider(
        api_key=settings.kite_api_key,
        api_secret=settings.kite_api_secret,
        access_token=access_token,
        expires_at=expires_at,
        on_session_invalid=on_session_invalid,
    )
