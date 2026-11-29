"""Provider-agnostic session state machine (NOT_CONFIGURED -> ACTIVE / EXPIRED / ERROR)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from market.session import IST


class ProviderSessionState(StrEnum):
    NOT_CONFIGURED = "NOT_CONFIGURED"
    LOGGED_OUT = "LOGGED_OUT"
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    ERROR = "ERROR"


def evaluate_provider_session_state(
    *,
    has_credentials: bool,
    has_token: bool,
    expires_at: datetime | None = None,
    last_error: str | None = None,
    now: datetime | None = None,
    requires_login: bool = True,
) -> ProviderSessionState:
    """Resolve current provider session state without vendor-specific branching."""
    if not has_credentials:
        return ProviderSessionState.NOT_CONFIGURED
    if last_error:
        if "expired" in last_error.lower():
            return ProviderSessionState.EXPIRED
        return ProviderSessionState.ERROR
    if requires_login and not has_token:
        return ProviderSessionState.LOGGED_OUT
    if expires_at is not None:
        stamp = (now or datetime.now(IST)).astimezone(IST)
        exp = expires_at.astimezone(IST) if expires_at.tzinfo else expires_at.replace(tzinfo=IST)
        if stamp >= exp:
            return ProviderSessionState.EXPIRED
    return ProviderSessionState.ACTIVE
