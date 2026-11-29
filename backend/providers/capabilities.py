"""Provider capability descriptor types and YAML configuration loader."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_DEFAULT_CAP_PATH = Path(__file__).resolve().parents[2] / "config" / "provider_capabilities.yaml"


@dataclass(frozen=True)
class HistoryIntervalLimit:
    interval: str
    canonical_interval: str
    max_days_per_request: int
    max_total_days: int | None
    includes_volume: bool = True


@dataclass(frozen=True)
class RateLimitSpec:
    per_second: float
    per_minute: int
    per_day: int


@dataclass(frozen=True)
class ProviderCapabilityDescriptor:
    provider_name: str
    max_live_symbols: int
    rate_limits: RateLimitSpec
    history_limits: dict[str, HistoryIntervalLimit]
    batch_quote_size: int
    single_instrument_quote_only: bool
    stream_carries_volume: bool
    supplies_option_greeks: bool
    supports_vix: bool
    vix_symbol: tuple[str, str] | None
    token_lifetime_hours: float | None
    token_reset_rule: str
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider_name": self.provider_name,
            "max_live_symbols": self.max_live_symbols,
            "rate_limits": {
                "per_second": self.rate_limits.per_second,
                "per_minute": self.rate_limits.per_minute,
                "per_day": self.rate_limits.per_day,
            },
            "history_limits": {
                k: {
                    "canonical_interval": v.canonical_interval,
                    "max_days_per_request": v.max_days_per_request,
                    "max_total_days": v.max_total_days,
                    "includes_volume": v.includes_volume,
                }
                for k, v in self.history_limits.items()
            },
            "batch_quote_size": self.batch_quote_size,
            "single_instrument_quote_only": self.single_instrument_quote_only,
            "stream_carries_volume": self.stream_carries_volume,
            "supplies_option_greeks": self.supplies_option_greeks,
            "supports_vix": self.supports_vix,
            "vix_symbol": list(self.vix_symbol) if self.vix_symbol else None,
            "token_lifetime_hours": self.token_lifetime_hours,
            "token_reset_rule": self.token_reset_rule,
            "notes": self.notes,
        }


def _parse_descriptor(name: str, raw: dict[str, Any]) -> ProviderCapabilityDescriptor:
    rl = raw.get("rate_limits") or {}
    hist_raw = raw.get("history_limits") or {}
    history_limits: dict[str, HistoryIntervalLimit] = {}
    for interval, spec in hist_raw.items():
        if not isinstance(spec, dict):
            continue
        max_total = spec.get("max_total_days")
        history_limits[str(interval)] = HistoryIntervalLimit(
            interval=str(interval),
            canonical_interval=str(spec.get("canonical_interval") or interval),
            max_days_per_request=int(spec.get("max_days_per_request") or 1),
            max_total_days=int(max_total) if max_total is not None else None,
            includes_volume=bool(spec.get("includes_volume", True)),
        )
    vix_ex = raw.get("vix_exchange")
    vix_sym = raw.get("vix_symbol")
    vix_pair = (str(vix_ex), str(vix_sym)) if vix_ex and vix_sym else None
    t_life = raw.get("token_lifetime_hours")
    return ProviderCapabilityDescriptor(
        provider_name=name,
        max_live_symbols=int(raw.get("max_live_symbols") or 0),
        rate_limits=RateLimitSpec(
            per_second=float(rl.get("per_second") or 0),
            per_minute=int(rl.get("per_minute") or 0),
            per_day=int(rl.get("per_day") or 0),
        ),
        history_limits=history_limits,
        batch_quote_size=int(raw.get("batch_quote_size") or 0),
        single_instrument_quote_only=bool(raw.get("single_instrument_quote_only", True)),
        stream_carries_volume=bool(raw.get("stream_carries_volume", False)),
        supplies_option_greeks=bool(raw.get("supplies_option_greeks", False)),
        supports_vix=bool(raw.get("supports_vix", False)),
        vix_symbol=vix_pair,
        token_lifetime_hours=float(t_life) if t_life is not None else None,
        token_reset_rule=str(raw.get("token_reset_rule") or "none"),
        notes=str(raw.get("notes") or ""),
    )


def load_provider_capabilities(
    path: Path | None = None,
) -> dict[str, ProviderCapabilityDescriptor]:
    cfg_path = path or _DEFAULT_CAP_PATH
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    providers = raw.get("providers") or {}
    return {
        str(name): _parse_descriptor(str(name), spec or {})
        for name, spec in providers.items()
    }


def get_capability_descriptor(
    provider_name: str,
    *,
    path: Path | None = None,
    connected_fallback: bool = False,
) -> ProviderCapabilityDescriptor:
    catalog = load_provider_capabilities(path)
    key = provider_name.strip().lower()
    if key in catalog:
        return catalog[key]
    if connected_fallback:
        return ProviderCapabilityDescriptor(
            provider_name=key,
            max_live_symbols=1000,
            rate_limits=RateLimitSpec(5.0, 200, 20000),
            history_limits={},
            batch_quote_size=50,
            single_instrument_quote_only=True,
            stream_carries_volume=False,
            supplies_option_greeks=False,
            supports_vix=False,
            vix_symbol=None,
            token_lifetime_hours=None,
            token_reset_rule="none",
            notes="Generic connected provider fallback descriptor.",
        )
    if "unconfigured" in catalog:
        return catalog["unconfigured"]
    return ProviderCapabilityDescriptor(
        provider_name=key,
        max_live_symbols=0,
        rate_limits=RateLimitSpec(0.0, 0, 0),
        history_limits={},
        batch_quote_size=0,
        single_instrument_quote_only=True,
        stream_carries_volume=False,
        supplies_option_greeks=False,
        supports_vix=False,
        vix_symbol=None,
        token_lifetime_hours=None,
        token_reset_rule="none",
        notes="Fallback unconfigured capability descriptor.",
    )


def resolve_provider_capability(
    provider: Any,
    *,
    path: Path | None = None,
) -> ProviderCapabilityDescriptor:
    """Fetch capability descriptor from a provider instance or config by name."""
    fn = getattr(provider, "capabilities", None)
    if callable(fn):
        desc = fn()
        if isinstance(desc, ProviderCapabilityDescriptor):
            return desc
    name = getattr(provider, "name", "unconfigured")
    connected = False
    if hasattr(provider, "status"):
        st = provider.status()
        connected = bool(getattr(st, "connected", False))
        if not connected and getattr(st, "session_state", None) == "NOT_CONFIGURED":
            return get_capability_descriptor("unconfigured", path=path)
    return get_capability_descriptor(str(name), path=path, connected_fallback=connected)
