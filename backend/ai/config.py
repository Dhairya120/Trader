"""YAML-driven configuration for free-tier LLM providers, endpoints, models, and caps."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LLM_CONFIG_PATH = ROOT / "config" / "llm.yaml"


@dataclass(frozen=True)
class LLMSafetyConfig:
    temperature: float = 0.0
    timeout_seconds: float = 30.0
    max_retries_on_429: int = 2
    backoff_base_seconds: float = 1.5
    backoff_max_seconds: float = 12.0
    max_schema_retries: int = 1
    per_run_cap: int = 15
    cache_enabled: bool = True
    cache_ttl_hours: int = 72
    never_relabel_cached_item: bool = True


@dataclass(frozen=True)
class LLMProviderConfig:
    name: str
    enabled: bool
    interface: str  # openai_compatible | anthropic_messages | mock
    base_url: str
    chat_completions_path: str
    docs_url: str
    rate_limits_url: str
    date_read: str
    default_model: str
    fallback_models: tuple[str, ...]
    structured_mode: str  # json_object | json_schema | prompt_json
    supports_json_schema: bool
    strict_schema_default: bool
    free_tier_rpm: int
    free_tier_rpd: int
    free_tier_tpm: int
    safety_rpm: int
    safety_daily_budget: int
    safety_per_run_cap: int

    @property
    def completions_url(self) -> str:
        base = self.base_url.rstrip("/")
        path = self.chat_completions_path.strip()
        if not base:
            return ""
        if not path:
            return base
        return base if base.endswith(path) else f"{base}{path}"


@dataclass(frozen=True)
class LLMConfig:
    date_read: str
    provider_order: tuple[str, ...]
    safety: LLMSafetyConfig
    providers: dict[str, LLMProviderConfig]


def load_llm_config(path: Path | None = None) -> LLMConfig:
    cfg_path = path or DEFAULT_LLM_CONFIG_PATH
    if not cfg_path.exists():
        return _default_config()

    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    safety_raw = raw.get("safety") or {}
    safety = LLMSafetyConfig(
        temperature=float(safety_raw.get("temperature", 0.0)),
        timeout_seconds=float(safety_raw.get("timeout_seconds", 30.0)),
        max_retries_on_429=int(safety_raw.get("max_retries_on_429", 2)),
        backoff_base_seconds=float(safety_raw.get("backoff_base_seconds", 1.5)),
        backoff_max_seconds=float(safety_raw.get("backoff_max_seconds", 12.0)),
        max_schema_retries=int(safety_raw.get("max_schema_retries", 1)),
        per_run_cap=int(safety_raw.get("per_run_cap", 15)),
        cache_enabled=bool(safety_raw.get("cache_enabled", True)),
        cache_ttl_hours=int(safety_raw.get("cache_ttl_hours", 72)),
        never_relabel_cached_item=bool(safety_raw.get("never_relabel_cached_item", True)),
    )

    providers: dict[str, LLMProviderConfig] = {}
    for name, p_raw in (raw.get("providers") or {}).items():
        if not isinstance(p_raw, dict):
            continue
        struct_raw = p_raw.get("structured_output") or {}
        free_raw = p_raw.get("free_tier_limits") or {}
        safe_raw = p_raw.get("configured_safety_limits") or {}
        providers[str(name).lower()] = LLMProviderConfig(
            name=str(name).lower(),
            enabled=bool(p_raw.get("enabled", True)),
            interface=str(p_raw.get("interface", "openai_compatible")),
            base_url=str(p_raw.get("base_url") or ""),
            chat_completions_path=str(p_raw.get("chat_completions_path") or "/chat/completions"),
            docs_url=str(p_raw.get("docs_url") or ""),
            rate_limits_url=str(p_raw.get("rate_limits_url") or ""),
            date_read=str(p_raw.get("date_read") or raw.get("date_read") or ""),
            default_model=str(p_raw.get("default_model") or ""),
            fallback_models=tuple(str(m) for m in (p_raw.get("fallback_models") or [])),
            structured_mode=str(struct_raw.get("mode", "json_object")),
            supports_json_schema=bool(struct_raw.get("supports_json_schema", False)),
            strict_schema_default=bool(struct_raw.get("strict_schema_default", False)),
            free_tier_rpm=int(free_raw.get("rpm", 15)),
            free_tier_rpd=int(free_raw.get("rpd", 500)),
            free_tier_tpm=int(free_raw.get("tpm", 100000)),
            safety_rpm=int(safe_raw.get("rpm", 10)),
            safety_daily_budget=int(safe_raw.get("daily_budget", 200)),
            safety_per_run_cap=int(safe_raw.get("per_run_cap", safety.per_run_cap)),
        )

    order = tuple(str(p).lower() for p in (raw.get("provider_order") or ["gemini", "groq"]))
    return LLMConfig(
        date_read=str(raw.get("date_read") or "2026-11-29"),
        provider_order=order,
        safety=safety,
        providers=providers,
    )


def _default_config() -> LLMConfig:
    return LLMConfig(
        date_read="2026-11-29",
        provider_order=("gemini", "groq"),
        safety=LLMSafetyConfig(),
        providers={
            "mock": LLMProviderConfig(
                name="mock",
                enabled=True,
                interface="mock",
                base_url="",
                chat_completions_path="",
                docs_url="offline://mock",
                rate_limits_url="offline://mock",
                date_read="2026-11-29",
                default_model="mock-deterministic-v1",
                fallback_models=(),
                structured_mode="json_object",
                supports_json_schema=True,
                strict_schema_default=True,
                free_tier_rpm=1000,
                free_tier_rpd=10000,
                free_tier_tpm=1000000,
                safety_rpm=1000,
                safety_daily_budget=10000,
                safety_per_run_cap=100,
            )
        },
    )

